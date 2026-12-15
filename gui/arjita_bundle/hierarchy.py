"""The design's cell tree, read from the .sch files: a symbol is a cell when
<name>.sym and <name>.sch sit in the design folder; a symbol file only in the
design folder is local (bundled); anything else is external (named only)."""
import os
import posixpath
import re
from dataclasses import dataclass, field

_INST = re.compile(r"^C \{([^}]+)\}")


class HierarchyError(Exception):
    pass


@dataclass
class Node:
    cell: str
    folder: str
    ref: str = None
    instances: int = 1
    children: list = field(default_factory=list)
    local_symbols: list = field(default_factory=list)
    external_symbols: list = field(default_factory=list)


def instance_symbols(sch_path):
    with open(sch_path, encoding="utf-8", errors="replace") as f:
        return [m.group(1) for m in map(_INST.match, f) if m]


def classify(sym, design_dir):
    design_dir = os.fspath(design_dir)
    if "/" not in sym and sym.endswith(".sym"):
        name = sym[:-4]
        if os.path.isfile(os.path.join(design_dir, sym)):
            if os.path.isfile(os.path.join(design_dir, name + ".sch")):
                return ("cell", name)
            return ("local", sym)
    return ("external", sym)


def build_tree(top_sch):
    top_sch = os.path.abspath(os.fspath(top_sch))
    if not os.path.isfile(top_sch):
        raise HierarchyError(f"no schematic {top_sch}")
    design_dir = os.path.dirname(top_sch)
    top = os.path.splitext(os.path.basename(top_sch))[0]
    placed = {}                                      # cell -> folder of its real bundle

    def visit(cell, folder, stack):
        if cell in stack:
            raise HierarchyError("cycle: " + " -> ".join(stack + [cell]))
        node = Node(cell, folder)
        placed[cell] = folder
        counts, order = {}, []
        for sym in instance_symbols(os.path.join(design_dir, cell + ".sch")):
            kind, value = classify(sym, design_dir)
            if kind == "cell":
                if value not in counts:
                    order.append(value)
                counts[value] = counts.get(value, 0) + 1
            elif kind == "local" and value not in node.local_symbols:
                node.local_symbols.append(value)
            elif kind == "external" and value not in node.external_symbols:
                node.external_symbols.append(value)
        node.local_symbols.sort()
        node.external_symbols.sort()
        for child in order:
            if child in stack + [cell]:
                raise HierarchyError("cycle: " + " -> ".join(stack + [cell, child]))
            if child in placed:
                target = posixpath.join(placed[child], child + ".arjita")
                ref = Node(child, folder, ref=posixpath.relpath(target, folder), instances=counts[child])
                node.children.append(ref)
            else:
                sub = visit(child, posixpath.join(folder, child), stack + [cell])
                sub.instances = counts[child]
                node.children.append(sub)
        return node

    return visit(top, top, [])


def real_nodes_postorder(root):
    out = []

    def walk(n):
        for c in n.children:
            if c.ref is None:
                walk(c)
        out.append(n)

    walk(root)
    return out
