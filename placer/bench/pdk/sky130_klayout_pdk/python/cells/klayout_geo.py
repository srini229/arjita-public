"""Pure klayout (pya/klayout.db) replacement for the narrow gdsfactory
API used by the sky130 PCell drawing code in this package.
"""

import math

import klayout.db as kdb

DBU = 0.001  # um per database unit, matches the sky130 process grid


def _to_dbu(value_um):
    return int(round(value_um / DBU))


def _snap_to_grid(value_um, grid_factor=1):
    grid_um = grid_factor * DBU
    return grid_um * math.floor(value_um / grid_um + 0.5)


def cell(func):
    return func


class Port:
    def __init__(self, center, orientation, width):
        self.center = center  # (x, y) in um
        self.orientation = orientation % 360  # degrees, multiple of 90
        self.width = width


def _rectangle_ports(w, l, centered):
    if centered:
        return {
            "e1": Port((-w / 2, 0), 180, l),
            "e2": Port((0, l / 2), 90, w),
            "e3": Port((w / 2, 0), 0, l),
            "e4": Port((0, -l / 2), 270, w),
        }
    return {
        "e1": Port((0, l / 2), 180, l),
        "e2": Port((w / 2, l), 90, w),
        "e3": Port((w, l / 2), 0, l),
        "e4": Port((w / 2, 0), 270, w),
    }


class Ref:
    def __init__(self, entries, ports=None):
        # list of (layer_spec, pya.Shape), all shapes in one cell
        self._entries = list(entries)
        # name -> Port, in the same (world) coordinate frame as the shapes;
        # kept in sync by move()/connect() below.
        self.ports = dict(ports) if ports else {}

    @property
    def _shapes(self):
        """Flat shape list, layer-spec-agnostic (bbox/move don't care)."""
        return [shape for _, shape in self._entries]

    def _bbox(self):
        box = kdb.Box()
        for shape in self._shapes:
            box += shape.bbox()
        return box

    @property
    def xmin(self):
        return self._bbox().left * DBU

    @property
    def xmax(self):
        return self._bbox().right * DBU

    @property
    def ymin(self):
        return self._bbox().bottom * DBU

    @property
    def ymax(self):
        return self._bbox().top * DBU

    def move(self, offset):
        dx, dy = offset
        t = kdb.Trans(_to_dbu(dx), _to_dbu(dy))
        for shape in self._shapes:
            shape.transform(t)
        for name, port in self.ports.items():
            self.ports[name] = Port((port.center[0] + dx, port.center[1] + dy), port.orientation, port.width)
        return self

    def movex(self, dx):
        return self.move((dx, 0))

    def movey(self, dy):
        return self.move((0, dy))

    def connect(self, port_name, other, allow_layer_mismatch=True, allow_width_mismatch=True, allow_type_mismatch=True):
        p = self.ports[port_name]
        op = other
        delta_rot = (op.orientation + 180 - p.orientation) % 360
        rot_index = int(round(delta_rot / 90)) % 4

        cx, cy = _to_dbu(p.center[0]), _to_dbu(p.center[1])
        tx, ty = _to_dbu(op.center[0]), _to_dbu(op.center[1])
        to_origin = kdb.Trans(-cx, -cy)
        rotate = kdb.Trans(rot_index, False, 0, 0)
        to_target = kdb.Trans(tx, ty)
        full = to_target * rotate * to_origin

        for shape in self._shapes:
            shape.transform(full)
        for name, port in self.ports.items():
            px, py = _to_dbu(port.center[0]), _to_dbu(port.center[1])
            new_pt = full * kdb.Point(px, py)
            self.ports[name] = Port(
                (new_pt.x * DBU, new_pt.y * DBU),
                port.orientation + delta_rot,
                port.width,
            )
        return self


def _shape_region(shape):
    if shape.is_box():
        return kdb.Region(shape.box)
    if shape.is_polygon():
        return kdb.Region(shape.polygon)
    if shape.is_path():
        return kdb.Region(shape.path.polygon())
    raise TypeError(f"unsupported shape type for boolean input: {shape}")


class Component:
    def __init__(self, name=None):
        self.layout = kdb.Layout()
        self.layout.dbu = DBU
        self.cell = self.layout.create_cell(name or "COMPONENT")
        self._layers = {}  # (gds_layer, gds_datatype) -> layer index in self.layout
        self.ports = {}  # name -> Port; populated by components.rectangle()

    def _layer(self, layer_spec):
        if layer_spec not in self._layers:
            gds_layer, gds_datatype = layer_spec
            self._layers[layer_spec] = self.layout.layer(gds_layer, gds_datatype)
        return self._layers[layer_spec]

    @property
    def xmin(self):
        return self.cell.bbox().left * self.layout.dbu

    @property
    def xmax(self):
        return self.cell.bbox().right * self.layout.dbu

    @property
    def ymin(self):
        return self.cell.bbox().bottom * self.layout.dbu

    @property
    def ymax(self):
        return self.cell.bbox().top * self.layout.dbu

    def add_ref(self, child):
        new_entries = []
        for layer_spec, src_li in child._layers.items():
            dst_li = self._layer(layer_spec)
            for shape in child.cell.shapes(src_li).each():
                new_entries.append((layer_spec, self.cell.shapes(dst_li).insert(shape)))
        return Ref(new_entries, ports=child.ports)

    def add_label(self, text="hello", position=(0.0, 0.0), layer="TEXT"):
        if isinstance(position, kdb.DPoint):
            x, y = position.x, position.y
        else:
            x, y = position
        li = self._layer(layer)
        trans = kdb.DTrans(0, False, x, y)
        self.cell.shapes(li).insert(kdb.DText(text, trans))

    def add_array(self, component, rows, columns, spacing):
        """Create an array of copies of component. See add_ref() docstring
        for the WARNING about eager copying and mutations after the call."""
        dx, dy = spacing
        new_entries = []
        for row in range(rows):
            for col in range(columns):
                ref = self.add_ref(component)
                ref.move((col * dx, row * dy))
                new_entries.extend(ref._entries)
        return Ref(new_entries)


class _Components:
    @staticmethod
    def rectangle(size, layer, centered=False):
        comp = Component("RECT")
        w, l = size
        w = _snap_to_grid(w, grid_factor=2)
        l = _snap_to_grid(l, grid_factor=2)
        if centered:
            box = kdb.DBox(-w / 2, -l / 2, w / 2, l / 2)
        else:
            box = kdb.DBox(0, 0, w, l)
        li = comp._layer(layer)
        comp.cell.shapes(li).insert(box)
        comp.ports = _rectangle_ports(w, l, centered)
        return comp


components = _Components()


def boolean(A, B, operation, layer, layer1=None, layer2=None):
    layer1 = layer1 or layer
    layer2 = layer2 or layer

    def region_of(operand, layer_spec):
        region = kdb.Region()
        if isinstance(operand, Component):
            li = operand._layers.get(layer_spec)
            if li is not None:
                shapes = operand.cell.shapes(li).each()
            else:
                shapes = ()
        else:  # Ref
            shapes = (shape for entry_layer, shape in operand._entries if entry_layer == layer_spec)
        for shape in shapes:
            region += _shape_region(shape)
        return region

    region_a = region_of(A, layer1)
    region_b = region_of(B, layer2)
    if operation == "A-B":
        result = region_a - region_b
    elif operation == "A+B":
        result = region_a + region_b
    elif operation == "A&B":
        result = region_a & region_b
    else:
        raise ValueError(f"unsupported boolean operation: {operation}")
    result.merge()

    comp = Component("BOOL")
    li = comp._layer(layer)
    comp.cell.shapes(li).insert(result)
    return comp
