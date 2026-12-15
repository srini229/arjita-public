#!/usr/bin/env python3
import importlib
import json
import os
import copy
import itertools
from fractions import Fraction
from collections import defaultdict
import numpy
import random
import z3
import bisect
import logging
import hierarchy_partition


class _Optional:
    """A module imported when first used. python-mip (the ILP and enumerative
    placers) and plotly (--draw) are not needed by the CP-SAT placer, nor by
    the code that imports Rect / Transformation / check_placement from here."""

    def __init__(self, name, what):
        self._name, self._what = name, what

    def __getattr__(self, attr):
        try:
            module = importlib.import_module(self._name)
        except ImportError as exc:
            raise ImportError(f"{self._what} needs the Python module {self._name.split('.')[0]!r}, "
                              f"which is not installed ({exc})") from None
        return getattr(module, attr)


mip = _Optional("mip", "the ILP and enumerative placers")
go = _Optional("plotly.graph_objects", "drawing a placement (--draw)")
px = _Optional("plotly.express", "drawing a placement (--draw)")

random.seed(0)
ATN = 'abstract_template_name'
CTN = 'concrete_template_name'


class HyperParameters:
    max_sequence_pairs = 1000
    max_block_variants = 100
    max_candidates = 10000
    max_solutions = 8
    Tmax = 0.5
    Tmin = 0.05
    alpha = 0.9995
    LAMBDA=1.0

class Rect:
  def __init__( self, llx=None, lly=None, urx=None, ury=None):
      self.llx = llx
      self.lly = lly
      self.urx = urx
      self.ury = ury

  def canonical( self):
      [llx,lly,urx,ury] = self.toList()
      if llx > urx: llx,urx = urx,llx
      if lly > ury: lly,ury = ury,lly
      return Rect( llx,lly,urx,ury)

  def toList( self):
      return [self.llx, self.lly, self.urx, self.ury]

  def __repr__( self):
      return str(self.toList())

  def overlaps(self, r):
      return self.urx > r.llx and self.llx < r.urx and self.ury > r.lly and self.lly < r.ury

class Transformation:
    @staticmethod
    def genTr( tag, *, w, h):
      sX,sY = { 'FN': (-1,1), 'FS': (1,-1), 'N': (1,1), 'S': (-1,-1)}[tag]
      return Transformation( sX=sX, sY=sY, oX=0 if sX==1 else w, oY=0 if sY==1 else h)

    def __init__( self, oX=0, oY=0, sX=1, sY=1):
        self.oX = oX
        self.oY = oY
        self.sX = sX
        self.sY = sY

    def __repr__( self):
      return f'Transformation(oX={self.oX}, oY={self.oY}, sX={self.sX}, sY={self.sY})'

    def toTuple(self):
      return self.oX, self.oY, self.sX, self.sY

    def toDict(self):
      return { 'oX':self.oX, 'oY':self.oY, 'sX':self.sX, 'sY':self.sY}

    def __eq__(self, other):
      return self.toTuple() == other.toTuple()

    def __hash__(self):
      return self.toTuple().__hash__()

    def hit( self, p):
        x,y = p
        return self.sX * x + self.oX, self.sY * y + self.oY

    def hitRect( self, r):
        llx,lly = self.hit( (r.llx, r.lly))
        urx,ury = self.hit( (r.urx, r.ury))
        return Rect( llx, lly, urx, ury)

    def inv(self):
        # A.sX 0    A.oX     B.sX 0    B.oX      1 0 0
        # 0    A.sY A.oY     0    B.sY B.oY      0 1 0
        # 0    0    1        0    0    1         0 0 1
        #
        # A.sX = B.sX
        # A.sY = B.sY
        # A.sX B.oX + A.oX = 0
        # A.sY B.oY + A.oY = 0
        # =>
        # B.oX = -A.oX / A.sX = -A.oX * A.sX
        # B.oY = -A.oY / A.sY = -A.oY * A.sY
        return Transformation( sX=self.sX,          sY=self.sY,
                               oX=-self.oX*self.sX, oY=-self.oY*self.sY)


    @staticmethod
    def mult( A, B):
        # A.sX 0    A.oX     B.sX 0    B.oX
        # 0    A.sY A.oY     0    B.sY B.oY
        # 0    0    1        0    0    1
        C = Transformation()
        C.sX = A.sX * B.sX
        C.sY = A.sY * B.sY
        C.oX = A.sX * B.oX + A.oX
        C.oY = A.sY * B.oY + A.oY
        return C

    def preMult( self, A):
      return self.__class__.mult( A, self)

    def postMult( self, A):
      return self.__class__.mult( self, A)


def transformation_for(bbox, x, y, flip_x, flip_y):
    llx, lly, urx, ury = bbox
    ox = (x + urx) if flip_x else (x - llx)
    oy = (y + ury) if flip_y else (y - lly)
    return {'oX': round(ox), 'oY': round(oy),
            'sX': -1 if flip_x else 1, 'sY': -1 if flip_y else 1}


def _same_template_groups(constraints):
    groups = []
    for constraint in constraints:
        if constraint['constraint'] == "SameTemplate":
            names = set(constraint['instances'])
            merged = False
            for i, g in enumerate(groups):
                if g & names:
                    groups[i] = g | names
                    merged = True
                    break
            if not merged:
                groups.append(names)
    return [sorted(g) for g in groups if len(g) > 1]


def generate_variant_pool(solve_fn, constraints, instance_map, module, nets, instance_sizes_all,
                           instance_pins_all, scale_factor, variant_time_limit=100.0,
                           max_area_regression=0.20, shrink_seeds=(None,), **solve_kwargs):
    pool = []
    seen_shapes = set()

    def try_add(extra_constraints, max_area=None, label=None, **kwargs):
        sol = solve_fn(constraints + extra_constraints, instance_map, module, nets,
                        instance_sizes_all, instance_pins_all, scale_factor, **{**solve_kwargs, **kwargs})
        if not sol:
            return None
        shape = (sol['width'], sol['height'])
        if shape in seen_shapes:
            return sol
        area = sol['width'] * sol['height']
        if max_area is not None and area > max_area:
            logging.info(f'Dropping dominated variant ({label}) for {module["name"]}: shape {shape} '
                         f'area {area} exceeds baseline by more than {max_area_regression * 100:.0f}% '
                         f'(cap {max_area:.0f})')
            return sol
        seen_shapes.add(shape)
        pool.append(sol)
        return sol

    baseline = try_add([])
    if not baseline:
        return pool
    max_area = (baseline['width'] * baseline['height']) * (1 + max_area_regression)

    total_item_area = sum(instance_sizes_all[n][0][0] * instance_sizes_all[n][0][1] for n in instance_map)
    target_side = total_item_area ** 0.5
    square_time_limit = 60.0
    for delta in [0.10, 0.20, 0.25, 0.30]:
        target = max(1, round(target_side * (1 + delta)))
        try_add([{'constraint': 'Boundary', 'max_width': target, 'max_height': target}],
                 max_area=max_area, label=f'square<={target}(delta={delta})', time_limit=square_time_limit)

    shrink_factors = [0.9, 0.8, 0.7, 0.6, 0.5]
    for factor in shrink_factors:
        target_w = max(1, round(baseline['width'] * factor))
        for seed in shrink_seeds:
            seed_kwargs = {} if seed is None else {'random_seed': seed}
            label = f'width<={target_w}' + ('' if seed is None else f',seed={seed}')
            try_add([{'constraint': 'Boundary', 'max_width': target_w}], max_area=max_area,
                     label=label, time_limit=variant_time_limit, **seed_kwargs)
    for factor in shrink_factors:
        target_h = max(1, round(baseline['height'] * factor))
        for seed in shrink_seeds:
            seed_kwargs = {} if seed is None else {'random_seed': seed}
            label = f'height<={target_h}' + ('' if seed is None else f',seed={seed}')
            try_add([{'constraint': 'Boundary', 'max_height': target_h}], max_area=max_area,
                     label=label, time_limit=variant_time_limit, **seed_kwargs)

    return pool


class sequence_pair_enumerator:
    def __init__(self, N:int, order:defaultdict, symmetry:defaultdict):
        self.pseq = [z3.Int("p_%s" % i) for i in range(N)]
        self.nseq = [z3.Int("n_%s" % i) for i in range(N)]
        self.solver = z3.Solver()
        self.N = N
        pseq, nseq = self.pseq, self.nseq
        self.solver.add([z3.And(0 <= pseq[i], pseq[i] <= (N-1), 0 <= nseq[i], nseq[i] <= (N-1)) for i in range(N)])
    
        self.solver.add(z3.Distinct([pseq[i] for i in range(N)]))
        self.solver.add(z3.Distinct([nseq[i] for i in range(N)]))
    
    # ordering constraint
        for key, val in order.items():
            for blocks in val:
                nblocks = len(blocks) - 1
                if key == 'left_to_right':  # (before, before)
                    self.solver.add(z3.And([pseq[blocks[i]] < pseq[blocks[i + 1]] for i in range(nblocks)]))
                    self.solver.add(z3.And([nseq[blocks[i]] < nseq[blocks[i + 1]] for i in range(nblocks)]))
                elif key == 'right_to_left': # (after, after)
                    self.solver.add(z3.And([pseq[blocks[i]] > pseq[blocks[i + 1]] for i in range(nblocks)]))
                    self.solver.add(z3.And([nseq[blocks[i]] > nseq[blocks[i + 1]] for i in range(nblocks)]))
                elif key == 'bottom_to_top': # (after, before)
                    self.solver.add(z3.And([pseq[blocks[i]] > pseq[blocks[i + 1]] for i in range(nblocks)]))
                    self.solver.add(z3.And([nseq[blocks[i]] < nseq[blocks[i + 1]] for i in range(nblocks)]))
                elif key == 'top_to_bottom': # (before, after)
                    self.solver.add(z3.And([pseq[blocks[i]] < pseq[blocks[i + 1]] for i in range(nblocks)]))
                    self.solver.add(z3.And([nseq[blocks[i]] > nseq[blocks[i + 1]] for i in range(nblocks)]))
    # symmetry constraint: 'V': pairs should be left or right and pairs should be both above or below self_sym
    # symmetry constraint: 'H': pairs should be above or below and pairs should be both left or right self_sym
        for key, val in symmetry.items():
            for blocks in val:
                units = [blocks[i][0] for i in range(len(blocks)) if len(blocks[i]) == 1]
                pairs = [blocks[i] for i in range(len(blocks)) if len(blocks[i]) == 2]
                for u in units:
                    for p in pairs:
                        if key == 'V':
                            # self_sym either above or below the pair or sandwiched
                            self.solver.add(
                                    z3.Or(
                                        z3.And(pseq[u] > pseq[p[0]], pseq[u] > pseq[p[1]], nseq[u] < nseq[p[0]], nseq[u] < nseq[p[1]]),
                                        z3.And(pseq[u] < pseq[p[0]], pseq[u] < pseq[p[1]], nseq[u] > nseq[p[0]], nseq[u] > nseq[p[1]]),
                                        z3.And(pseq[u] > pseq[p[0]], pseq[u] < pseq[p[1]], nseq[u] > nseq[p[0]], nseq[u] < nseq[p[1]]),
                                        z3.And(pseq[u] < pseq[p[0]], pseq[u] > pseq[p[1]], nseq[u] < nseq[p[0]], nseq[u] > nseq[p[1]])
                                        )
                                    )
                        elif key == 'H':
                            # self_sym either left or right of the pair or sandwiched
                            self.solver.add(
                                    z3.Or(
                                        z3.And(pseq[u] > pseq[p[0]], pseq[u] > pseq[p[1]], nseq[u] > nseq[p[0]], nseq[u] > nseq[p[1]]),
                                        z3.And(pseq[u] < pseq[p[0]], pseq[u] < pseq[p[1]], nseq[u] < nseq[p[0]], nseq[u] < nseq[p[1]]),
                                        z3.And(pseq[u] > pseq[p[0]], pseq[u] < pseq[p[1]], nseq[u] < nseq[p[0]], nseq[u] > nseq[p[1]]),
                                        z3.And(pseq[u] < pseq[p[0]], pseq[u] > pseq[p[1]], nseq[u] > nseq[p[0]], nseq[u] < nseq[p[1]])
                                        )
                                    )
    
                if len(units):
                    for i in range(len(units)):
                        for j in range(i + 1, len(units)):
                            if key == 'V':
                                # units are vertical
                                self.solver.add(
                                        z3.Or(
                                            z3.And(pseq[units[i]] > pseq[units[j]], nseq[units[i]] < nseq[units[j]]),
                                            z3.And(pseq[units[i]] < pseq[units[j]], nseq[units[i]] > nseq[units[j]])
                                            )
                                        )
                            elif key == 'H':
                                # units are horizontal
                                self.solver.add(
                                        z3.Or(
                                            z3.And(pseq[units[i]] > pseq[units[j]], nseq[units[i]] > nseq[units[j]]),
                                            z3.And(pseq[units[i]] < pseq[units[j]], nseq[units[i]] < nseq[units[j]])
                                            )
                                        )
    
                for p in pairs:
                    if key == 'V':
                        # pair is horizontal
                        self.solver.add(
                                z3.Or(
                                    z3.And([pseq[p[0]] > pseq[p[1]], nseq[p[0]] > nseq[p[1]]]),
                                    z3.And([pseq[p[0]] < pseq[p[1]], nseq[p[0]] < nseq[p[1]]])
                                    )
                                )
                    elif key == 'H':
                        # pair is vertical
                        self.solver.add(
                                z3.Or(
                                    z3.And([pseq[p[0]] > pseq[p[1]], nseq[p[0]] < nseq[p[1]]]),
                                    z3.And([pseq[p[0]] < pseq[p[1]], nseq[p[0]] > nseq[p[1]]])
                                    )
                                )
                for i in range(len(pairs)):
                    p = pairs[i]
                    for j in range(i + 1, len(pairs)):
                        q = pairs[j]
                        if key == 'V':
                            # pairs or above/below or sandwiched
                            self.solver.add(
                                    z3.Or(
                                        z3.And(
                                            pseq[p[0]] > pseq[q[0]], pseq[p[1]] > pseq[q[0]], nseq[p[0]] < nseq[q[0]], nseq[p[1]] < nseq[q[0]],
                                            pseq[p[0]] > pseq[q[1]], pseq[p[1]] > pseq[q[0]], nseq[p[0]] < nseq[q[1]], nseq[p[1]] < nseq[q[1]]
                                            ), # above/below
                                        z3.And(
                                            pseq[p[0]] < pseq[q[0]], pseq[p[1]] < pseq[q[0]], nseq[p[0]] > nseq[q[0]], nseq[p[1]] > nseq[q[0]],
                                            pseq[p[0]] < pseq[q[1]], pseq[p[1]] < pseq[q[1]], nseq[p[0]] > nseq[q[1]], nseq[p[1]] > nseq[q[1]]
                                            ),
                                        z3.And(pseq[p[0]] < pseq[q[0]], pseq[p[1]] > pseq[q[1]], nseq[p[0]] < nseq[q[0]], nseq[p[1]] > nseq[q[1]]), # sandwiched
                                        z3.And(pseq[p[0]] < pseq[q[1]], pseq[p[1]] > pseq[q[0]], nseq[p[1]] < nseq[q[0]], nseq[p[1]] > nseq[q[0]]), 
                                        z3.And(pseq[p[0]] > pseq[q[0]], pseq[p[1]] < pseq[q[1]], nseq[p[0]] > nseq[q[0]], nseq[p[1]] < nseq[q[1]]),
                                        z3.And(pseq[p[0]] > pseq[q[1]], pseq[p[1]] < pseq[q[0]], nseq[p[0]] > nseq[q[1]], nseq[p[1]] < nseq[q[0]])
                                        )
                                    )
                        elif key == 'H':
                            # self_sym either left or right of the pair or sandwiched
                            self.solver.add(
                                    z3.Or(
                                        z3.And(
                                            pseq[p[0]] > pseq[q[0]], pseq[p[1]] > pseq[q[0]], nseq[p[0]] > nseq[q[0]], nseq[p[1]] > nseq[q[0]],
                                            pseq[p[0]] > pseq[q[1]], pseq[p[1]] > pseq[q[1]], nseq[p[0]] > nseq[q[1]], nseq[p[1]] > nseq[q[1]]
                                            ), # left/right
                                        z3.And(
                                            pseq[p[0]] < pseq[q[0]], pseq[p[1]] < pseq[q[0]], nseq[p[0]] < nseq[q[0]], nseq[p[1]] < nseq[q[0]],
                                            pseq[p[0]] < pseq[q[1]], pseq[p[1]] < pseq[q[1]], nseq[p[0]] < nseq[q[1]], nseq[p[1]] < nseq[q[1]]
                                            ),
                                        z3.And(pseq[p[0]] < pseq[q[0]], pseq[p[1]] > pseq[q[1]], nseq[p[0]] > nseq[q[0]], nseq[p[1]] < nseq[q[1]]), # sandwiched
                                        z3.And(pseq[p[0]] < pseq[q[1]], pseq[p[1]] > pseq[q[0]], nseq[p[1]] > nseq[q[0]], nseq[p[1]] < nseq[q[0]]), 
                                        z3.And(pseq[p[0]] > pseq[q[0]], pseq[p[1]] < pseq[q[1]], nseq[p[0]] < nseq[q[0]], nseq[p[1]] > nseq[q[1]]),
                                        z3.And(pseq[p[0]] > pseq[q[1]], pseq[p[1]] < pseq[q[0]], nseq[p[0]] < nseq[q[1]], nseq[p[1]] > nseq[q[0]])
                                        )
                                    )
    
    def get_seq(self):
        if self.solver.check() == z3.sat:
            pos_seq = [0] * self.N
            neg_seq = [0] * self.N
            model = self.solver.model()
            for i in range(self.N):
                pos_seq[model[self.pseq[i]].as_long()] = i
                neg_seq[model[self.nseq[i]].as_long()] = i
            sol = z3.And([v == z3.IntVal(model[v]) for v in (self.pseq + self.nseq) ])
            self.solver.append(z3.Not(sol))
            return (pos_seq, neg_seq)
        return None


def make_sequence_pair_enumerator(constraints, instance_map: dict):
    """Build a fresh sequence_pair_enumerator for these Order/SymmetricBlocks
    constraints. Each call to the returned object's .get_seq() lazily draws
    ONE more distinct sequence pair from Z3 (None once exhausted) -- callers
    that only need a handful of sequence pairs (e.g. the SA placer's initial
    solution and its periodic reseeds) should hold onto and call this
    directly rather than materializing enumerate_sequence_pairs' whole list.
    """
    order = defaultdict(list)
    symm  = defaultdict(list)
    for constraint in constraints:
        if constraint['constraint'] == "Order":
            order[constraint['direction']].append([instance_map[i] for i in constraint["instances"]])
        elif constraint['constraint'] == "SymmetricBlocks":
            pairs = constraint['pairs']
            symm[constraint['direction']].append([[instance_map[i] for i in pair] for pair in pairs])
    return sequence_pair_enumerator(len(instance_map), order, symm)


def enumerate_sequence_pairs(constraints, instance_map: dict, max_sequences: int):
    sp_enum = make_sequence_pair_enumerator(constraints, instance_map)
    sequence_pairs = list()
    count = 1
    ps = sp_enum.get_seq()
    while (count <= max_sequences) and ps:
        sequence_pairs.append(ps)
        ps = sp_enum.get_seq()
        count += 1

    return sequence_pairs


def enumerate_block_variants(constraints, instance_map: dict, variant_counts: dict, max_variants: int):

    # Group instances that should use the same concrete template
    groups = list()
    grouped_instances = set()
    for constraint in constraints:
        if constraint['constraint'] == "SameTemplate":
            set_of_instances = set(constraint["instances"])
            grouped_instances = set.union(grouped_instances, set_of_instances)
            group_exists = False
            for i, group in enumerate(groups):
                if set.intersection(set_of_instances, group):
                    groups[i] = set.union(set_of_instances, group)
                    group_exists = True
                    break
            if not group_exists:
                groups.append(set_of_instances)

    # Create groups for isolated instances
    for instance in instance_map.keys():
        if instance not in grouped_instances:
            groups.append({instance})

    # Enumerate
    group_variants = list()
    for i, group in enumerate(groups):
        for instance in group:  # get an instance from the set
            break
        group_variants.append([k for k in range(variant_counts[instance])])

    count = 1
    variants = list()
    for variant in itertools.product(*group_variants):
        selection = [0]*len(instance_map)
        for i, v in enumerate(variant):
            # Assign variant v to all instances of i^th group
            for instance in groups[i]:
                selection[instance_map[instance]] = v
        variants.append(tuple(selection))
        count += 1
        if count > max_variants:
            break
    return variants


def place_sequence_pair(constraints, instance_map, instance_sizes, sequence_pair, wires=None, scale_factor=1):

    model = mip.Model(sense=mip.MINIMIZE, solver_name=mip.GRB)
    model.verbose = 0 # set to one to see more progress output with the solver

    upper_bound = 1e9  # 100mm=100e6nm=1e9 angstrom
    model.add_var(name='W', lb=0, ub=upper_bound)
    model.add_var(name='H', lb=0, ub=upper_bound)

    for name, _ in instance_map.items():

        size = dict(zip('xy', instance_sizes[name]))

        # Define instance variables
        for tag in ['llx', 'lly', 'urx', 'ury']:
            model.add_var(name=f'{name}_{tag}', lb=0, ub=upper_bound)
        for tag in ['fx', 'fy']:
            model.add_var(name=f'{name}_{tag}', var_type=mip.BINARY)

        # Instance width and height
        model += model.var_by_name(f'{name}_urx') - model.var_by_name(f'{name}_llx') == size['x'], f'size_x_{name}'
        model += model.var_by_name(f'{name}_ury') - model.var_by_name(f'{name}_lly') == size['y'], f'size_y_{name}'

        # All instances within the bounding box
        model += model.var_by_name(f'{name}_urx') <= model.var_by_name('W'), f'{name}_W'
        model += model.var_by_name(f'{name}_ury') <= model.var_by_name('H'), f'{name}_H'

    # Constraints implied by the sequence pairs
    reverse_map = {v: k for k, v in instance_map.items()}
    pair_gaps = _pair_gaps(constraints, scale_factor)
    instance_pos = {reverse_map[index]: i for i, index in enumerate(sequence_pair[0])}
    instance_neg = {reverse_map[index]: i for i, index in enumerate(sequence_pair[1])}
    for index0, index1 in itertools.combinations(reverse_map, 2):
        name0 = reverse_map[index0]
        name1 = reverse_map[index1]
        assert name0 != name1
        g = pair_gaps.get(frozenset((name0, name1)), 0)
        if instance_pos[name0] < instance_pos[name1] and instance_neg[name0] < instance_neg[name1]:    # bb = LEFT
            model += model.var_by_name(f'{name0}_urx') + g <= model.var_by_name(f'{name1}_llx'), f'bb_{name0}_{name1}'
        elif instance_pos[name0] > instance_pos[name1] and instance_neg[name0] > instance_neg[name1]:  # aa = RIGHT
            model += model.var_by_name(f'{name1}_urx') + g <= model.var_by_name(f'{name0}_llx'), f'aa_{name0}_{name1}'
        elif instance_pos[name0] < instance_pos[name1] and instance_neg[name0] > instance_neg[name1]:  # ba = ABOVE
            model += model.var_by_name(f'{name1}_ury') + g <= model.var_by_name(f'{name0}_lly'), f'ba_{name0}_{name1}'
        elif instance_pos[name0] > instance_pos[name1] and instance_neg[name0] < instance_neg[name1]:  # ab = BELOW
            model += model.var_by_name(f'{name0}_ury') + g <= model.var_by_name(f'{name1}_lly'), f'ab_{name0}_{name1}'
        else:
            assert False

    # Parse constraints
    net_priority = dict()
    ctr = 0
    for constraint in constraints:
        if constraint['constraint'] == "Boundary":
            if max_width := constraint['max_width'] if 'max_width' in constraint else False:
                model += model.var_by_name('W') <= max_width, f'boundary_W'
            if max_height := constraint['max_height'] if 'max_height' in constraint else False:
                model += model.var_by_name('H') <= max_height, f'boundary_H'

        elif constraint['constraint'] == "AspectRatio":
            # ratio_low <= W/H <= ratio_high (ALIGN's AspectRatio): linear in W and H, and always feasible --
            # whitespace makes up the difference -- so the area objective cannot pick a long strip
            if constraint.get('ratio_low'):
                model += model.var_by_name('W') >= float(constraint['ratio_low']) * model.var_by_name('H'), 'aspect_low'
            if constraint.get('ratio_high'):
                model += model.var_by_name('W') <= float(constraint['ratio_high']) * model.var_by_name('H'), 'aspect_high'

        elif constraint['constraint'] == "Order":
            insts = constraint["instances"]
            for i in range(len(insts) - 1):
                i0 = insts[i]
                i1 = insts[i + 1]
                if constraint["direction"] == 'left_to_right':
                    model += model.var_by_name(f'{i0}_urx') <= model.var_by_name(f'{i1}_llx'), f'order_lr_{i0}_{i1}'
                elif constraint["direction"] == 'right_to_left':
                    model += model.var_by_name(f'{i0}_llx') >= model.var_by_name(f'{i1}_urx'), f'order_rl_{i0}_{i1}'
                elif constraint["direction"] == 'bottom_to_top':
                    model += model.var_by_name(f'{i0}_ury') <= model.var_by_name(f'{i1}_lly'), f'order_bt_{i0}_{i1}'
                elif constraint["direction"] == 'top_to_bottom':
                    model += model.var_by_name(f'{i0}_lly') >= model.var_by_name(f'{i1}_ury'), f'order_tb_{i0}_{i1}'

        elif constraint['constraint'] == "PlaceOnBoundary":
            # Never implemented: constraint.instances_on(...) has no such
            # method on the dict-based constraint representation used here.
            # This branch was dead code (compared a dict to a string, so
            # never matched) until this fix made it reachable; rather than
            # fabricate a real implementation, surface it instead of a
            # silent no-op.
            logging.warning(f'PlaceOnBoundary constraint is not implemented; ignoring: {constraint}')

        elif constraint['constraint'] == "NetPriority":
            nets = constraint['nets']
            weight = constraint['weight']
            for net in nets:
                net_priority[net] = weight

        elif constraint['constraint'] == "Align":
            instances = constraint['instances']
            line = constraint['line']
            supported_lines = {'h_bottom': 'lly', 'h_top': 'ury', 'v_left': 'llx', 'v_right': 'urx'}
            assert line in supported_lines, f'{line} not supported. Please choose among {supported_lines.keys()}'
            axis = supported_lines[line]
            i0 = instances[0]
            for i1 in instances[1:]:
                model += model.var_by_name(f'{i0}_{axis}') == model.var_by_name(f'{i1}_{axis}'), f'{i0}_{i1}_{axis}'

        elif constraint['constraint'] == "SymmetricBlocks":
            pairs = constraint['pairs']
            axis = 'x' if constraint['direction'] == 'V' else 'y'
            orth = 'y' if constraint['direction'] == 'V' else 'x'
            symmetry_line = model.add_var(lb=0, ub=upper_bound)
            for pair in pairs:
                if len(pair) == 1:
                     #rel_tol = 10  # max distance from symmetry line should be less than 1/10th the block width
                     #model += (1-1/rel_tol)*(model.var_by_name(f'{pair[0]}_ll{axis}') + model.var_by_name(f'{pair[0]}_ur{axis}')) <= 2*symmetry_line
                     #model += (1+1/rel_tol)*(model.var_by_name(f'{pair[0]}_ll{axis}') + model.var_by_name(f'{pair[0]}_ur{axis}')) >= 2*symmetry_line
                    model += (model.var_by_name(f'{pair[0]}_ll{axis}') + model.var_by_name(f'{pair[0]}_ur{axis}')) == 2*symmetry_line, f'symm_{pair[0]}_{ctr}'
                else:
                    model += model.var_by_name(f'{pair[0]}_ll{axis}') + model.var_by_name(f'{pair[0]}_ur{axis}') + \
                             model.var_by_name(f'{pair[1]}_ll{axis}') + model.var_by_name(f'{pair[1]}_ur{axis}') == \
                             4*symmetry_line, f'symm_{pair[0]}_{pair[1]}_{ctr}'
                    model += model.var_by_name(f'{pair[0]}_ll{orth}') + model.var_by_name(f'{pair[0]}_ur{orth}') - model.var_by_name(f'{pair[1]}_ll{orth}') - model.var_by_name(f'{pair[1]}_ur{orth}') == 0, f'symm_1_{pair[0]}_{pair[1]}_{ctr}'
            ctr += 1

        elif constraint['constraint'] == "Spread":
            instances = constraint['instances']
            distance = constraint['distance'] * scale_factor
            axis = 'x' if constraint['direction'] == 'horizontal' else 'y'
            # TODO: If the elements are already ordered in sequence pair, no need to introduce a binary variable!
            for i0, i1 in itertools.combinations(instances, 2):
                var = model.add_var(var_type=mip.BINARY)
                model += distance - model.var_by_name(f'{i1}_ll{axis}') + model.var_by_name(f'{i0}_ur{axis}') - upper_bound*var <= 0, f'spread_{i0}_{i1}_{axis}0'
                model += distance - model.var_by_name(f'{i0}_ll{axis}') + model.var_by_name(f'{i1}_ur{axis}') - upper_bound*(1-var) <= 0, f'spread_{i0}_{i1}_{axis}1'

    hpwl_ub = max(1, round(2 * upper_bound * sum(net_priority.get(n, 1) for n in wires))) if wires else 1
    model.add_var(name='HPWL', lb=0, ub=hpwl_ub)
    if wires:
        for wire_name, instance_bbox in wires.items():
            for tag, axis in itertools.product(['ll', 'ur'], ['x', 'y']):
                model.add_var(name=f'{wire_name}_{tag}{axis}')

            for instance, bbox in instance_bbox:
                size = dict(zip("xy", instance_sizes[instance]))
                box_origin = {'x': instance_sizes[instance][2], 'y': instance_sizes[instance][3]}
                for (tag, axis), raw_offset in zip(itertools.product(['ll', 'ur'], ['x', 'y']), bbox):
                    offset = raw_offset - box_origin[axis]
                    eqn = model.var_by_name(f'{instance}_ll{axis}') + offset + (size[axis] - 2*offset) * model.var_by_name(f'{instance}_f{axis}')
                    model += eqn <= model.var_by_name(f'{wire_name}_ur{axis}'), f'wl_{wire_name}_ur{axis}_{instance}_{abs(offset)}'
                    model += model.var_by_name(f'{wire_name}_ll{axis}') <= eqn, f'wl_{wire_name}_ll{axis}_{instance}_{abs(offset)}'

        model += \
            mip.xsum(net_priority.get(wire_name, 1) * model.var_by_name(f'{wire_name}_ur{axis}') for wire_name in wires for axis in ['x', 'y']) - \
            mip.xsum(net_priority.get(wire_name, 1) * model.var_by_name(f'{wire_name}_ll{axis}') for wire_name in wires for axis in ['x', 'y']) == \
            model.var_by_name('HPWL'), f'HPWL_{wire_name}'

    else:
        model += model.var_by_name('HPWL') == 0

    # Minimize the perimeter of the bounding box and normalized HPWL
    scale_hpwl = 1/len(wires) if wires else 1

    model.objective = mip.xsum([model.var_by_name('W'), model.var_by_name('H'), scale_hpwl * model.var_by_name('HPWL')])

#model.write(f'model.lp')

    # Solve
    model.verbose = 0
    # tight tolerances: at the defaults a solution could leave two abutting
    # blocks a fraction of a unit into each other (coordinates ~1e4-1e5), and
    # the overlap check below exit()ed on the rounded result
    model.infeas_tol = 1e-9
    model.integer_tol = 1e-9
    status = model.optimize(max_seconds_same_incumbent=60.0, max_seconds=500)
    if status == mip.OptimizationStatus.OPTIMAL:
        logging.debug(f'optimal solution found : objective={model.objective_value}')
    elif status == mip.OptimizationStatus.FEASIBLE:
        logging.debug(f'solution with objective {model.objective_value} current lower bound: {model.objective_bound}')
    else:
        logging.debug('No solution to ILP')
        return False

    if status == mip.OptimizationStatus.OPTIMAL or status == mip.OptimizationStatus.FEASIBLE:
        if model.verbose:
            logging.debug('Solution:')
            for v in model.vars:
                logging.debug(f'\t{v.name} {v.x}')
            logging.debug(f'Number of solutions: {model.num_solutions}')

    # Extract solution
    transformations = dict()
    for name, _ in instance_map.items():
        fx = model.var_by_name(f'{name}_fx').x > 0.5
        fy = model.var_by_name(f'{name}_fy').x > 0.5
        width, height, llx, lly = instance_sizes[name][:4]
        bbox = (llx, lly, llx + width, lly + height)
        transformations[name] = transformation_for(
            bbox, model.var_by_name(f'{name}_llx').x, model.var_by_name(f'{name}_lly').x, fx, fy)
    # overlap checker
    for inst0 in instance_map.keys():
        r0 = [model.var_by_name(f'{inst0}_llx').x, model.var_by_name(f'{inst0}_lly').x,
        model.var_by_name(f'{inst0}_urx').x, model.var_by_name(f'{inst0}_ury').x]
        r0 = [round(i) for i in r0]
        for inst1 in instance_map.keys():
            if inst0 == inst1: continue
            r1 = [model.var_by_name(f'{inst1}_llx').x, model.var_by_name(f'{inst1}_lly').x,
            model.var_by_name(f'{inst1}_urx').x, model.var_by_name(f'{inst1}_ury').x]
            r1 = [round(i) for i in r1]
            if r0[2] > r1[0] and r0[0] < r1[2] and r0[3] > r1[1] and r0[1] < r1[3]:
                logging.error(f'Blocks {inst0} {inst1} {r0} {r1} overlap')
                exit()

    w = round(model.var_by_name('W').x)
    h = round(model.var_by_name('H').x)
    hyper_params = HyperParameters()
    solution = {
        'cost': (w*h + model.var_by_name('HPWL').x * hyper_params.LAMBDA),
        'width': w,
        'height': h,
        'area': w*h,
        'hpwl': model.var_by_name('HPWL').x / scale_hpwl,
        'transformations': transformations,
        'model': model,
        'sequence_pair': copy.deepcopy(sequence_pair),
    }
    return solution


def _pair_gaps(constraints, scale_factor=1):
    """{frozenset((a, b)): gap} from PairGap constraints ({"constraint":
    "PairGap", "instances": [a, b], "distance": d}): the two instances end up
    at least d apart along whichever axis separates them -- not along both,
    as a horizontal plus a vertical Spread would demand. The xschem flow uses
    it for the room island body-contact rings need between devices."""
    out = {}
    for c in constraints:
        if c.get('constraint') == 'PairGap':
            a, b = c['instances']
            out[frozenset((a, b))] = max(out.get(frozenset((a, b)), 0), c['distance'] * scale_factor)
    return out


def _gurobi_area_solution(model, scale_hpwl, time_limit):
    """{var name: value} minimizing the TRUE bounding-box area W*H (+ the same
    normalized HPWL term) over `model`'s constraints, solved by gurobipy as a
    non-convex quadratic program -- python-mip only models linear objectives,
    hence the W+H perimeter proxy. None if gurobipy is missing or finds no
    solution in `time_limit` seconds."""
    try:
        import gurobipy as gp
        import tempfile
    except ImportError:
        return None
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, 'ilp.lp')
        model.write(path)
        g = gp.read(path)
    g.Params.OutputFlag = 0
    g.Params.NonConvex = 2
    g.Params.IntFeasTol = 1e-9     # big-M non-overlap: see place_using_ilp
    g.Params.TimeLimit = time_limit
    W, H, hp = g.getVarByName('W'), g.getVarByName('H'), g.getVarByName('HPWL')
    g.setObjective(W * H + scale_hpwl * hp, gp.GRB.MINIMIZE)
    g.optimize()
    if g.SolCount == 0:
        return None
    return {v.VarName: v.X for v in g.getVars()}


def place_using_ilp(constraints, instance_map, module, nets, instance_sizes_all, instance_pins_all, scale_factor,
                     time_limit=None, area_objective='perimeter'):
    """...; `area_objective` 'perimeter' (python-mip's linear W+H proxy, the
    default) or 'area' (true W*H, via gurobipy -- see _gurobi_area_solution;
    falls back to the perimeter objective if that is unavailable)."""
    model = mip.Model(sense=mip.MINIMIZE, solver_name=mip.GRB)
    model.verbose = 0 # set to one to see more progress output with the solver

    maxW = sum([max([wh[0] for wh in v]) for k, v in instance_sizes_all.items()])
    maxH = sum([max([wh[1] for wh in v]) for k, v in instance_sizes_all.items()])
    upper_bound = max(maxW, maxH)  # 100mm=100e6nm=1e9 angstrom
    model.add_var(name='W', lb=0, ub=upper_bound)
    model.add_var(name='H', lb=0, ub=upper_bound)

    instance_names = list(instance_map.keys())
    for name in instance_names:
        # Define instance variables
        # integer coordinates: sizes are whole database units, and a
        # continuous solver returned half-units -- round() (half to even) then
        # put two abutting blocks 1 unit into each other and the overlap
        # check below exit()ed the whole process
        for tag in ['x', 'y']:
            model.add_var(name=f'{name}_{tag}', lb=0, ub=upper_bound, var_type=mip.INTEGER)
        for tag in ['width', 'height']:
            model.add_var(name=f'{name}_{tag}', lb=0, ub=upper_bound)
        for tag in ['fx', 'fy']:
            model.add_var(name=f'{name}_{tag}', var_type=mip.BINARY)
        numvariants = len(instance_sizes_all[name])
        if numvariants > 1:
            sel_vars = [model.add_var(name=f'{name}_sel_{i}', var_type=mip.BINARY) for i in range(len(instance_sizes_all[name]))]
            model += mip.xsum(sel_vars) == 1, f'select_{name}'
            model += model.var_by_name(f'{name}_width') == mip.xsum([instance_sizes_all[name][i][0] * sel_vars[i] for i in range(len(sel_vars))]), f'width_sel_{name}'
            model += model.var_by_name(f'{name}_height') == mip.xsum([instance_sizes_all[name][i][1] * sel_vars[i] for i in range(len(sel_vars))]), f'height_sel_{name}'
        elif numvariants == 1:
            model += model.var_by_name(f'{name}_width') == instance_sizes_all[name][0][0], f'width_sel_{name}'
            model += model.var_by_name(f'{name}_height') == instance_sizes_all[name][0][1], f'height_sel_{name}'
        else:
            assert False, f'Num variants of {name} is 0'
        model += model.var_by_name(f'{name}_width') + model.var_by_name(f'{name}_x') <= model.var_by_name('W'), f'width_{name}'
        model += model.var_by_name(f'{name}_height') + model.var_by_name(f'{name}_y') <= model.var_by_name('H'), f'height_{name}'

    for group in _same_template_groups(constraints):
        group = [n for n in group if n in instance_map]
        if len(group) < 2:
            continue
        rep = group[0]
        nrep = len(instance_sizes_all[rep])
        if nrep <= 1:
            continue  # only one variant available -- nothing to force
        for other in group[1:]:
            nother = len(instance_sizes_all[other])
            assert nother == nrep, (
                f"SameTemplate group {group} has instances with different variant "
                f"counts ({rep}={nrep}, {other}={nother}); can't force a shared choice")
            for i in range(nrep):
                model += model.var_by_name(f'{rep}_sel_{i}') == model.var_by_name(f'{other}_sel_{i}'), f'sametemplate_{rep}_{other}_{i}'

    # Parse constraints
    net_priority = dict()
    ctr = 0
    symmctr = 0
    spreadx = defaultdict(int)
    spready = defaultdict(int)
    orderpairs = set()
    for constraint in constraints:
        if constraint['constraint'] == "Spread":
            instances = constraint['instances']
            distance = constraint['distance'] * scale_factor
            for i0, i1 in itertools.combinations(instances, 2):
                if constraint['direction'] == 'horizontal':
                    spreadx[(i0, i1)] = distance
                    spreadx[(i1, i0)] = distance
                elif constraint['direction'] == 'vertical':
                    spready[(i0, i1)] = distance
                    spready[(i1, i0)] = distance
    # PairGap: apart by the gap on SOME axis -- the solvers' non-overlap
    # disjunction already takes the x or the y spread, whichever separates
    for pair, gap in _pair_gaps(constraints, scale_factor).items():
        i0, i1 = sorted(pair)
        for a, b in ((i0, i1), (i1, i0)):
            spreadx[(a, b)] = max(spreadx[(a, b)], gap)
            spready[(a, b)] = max(spready[(a, b)], gap)

    for constraint in constraints:
        if constraint['constraint'] == "Boundary":
            if max_width := constraint['max_width'] if 'max_width' in constraint else False:
                model += model.var_by_name('W') <= max_width, f'boundary_W'
            if max_height := constraint['max_height'] if 'max_height' in constraint else False:
                model += model.var_by_name('H') <= max_height, f'boundary_H'

        elif constraint['constraint'] == "AspectRatio":
            # ratio_low <= W/H <= ratio_high (ALIGN's AspectRatio): linear in W and H, and always feasible --
            # whitespace makes up the difference -- so the area objective cannot pick a long strip
            if constraint.get('ratio_low'):
                model += model.var_by_name('W') >= float(constraint['ratio_low']) * model.var_by_name('H'), 'aspect_low'
            if constraint.get('ratio_high'):
                model += model.var_by_name('W') <= float(constraint['ratio_high']) * model.var_by_name('H'), 'aspect_high'

        elif constraint['constraint'] == "Order":
            insts = constraint["instances"]
            for i0, i1 in itertools.combinations(insts, 2):
                orderpairs.add((i0, i1))
                orderpairs.add((i1, i0))
            for i in range(len(insts) - 1):
                i0 = insts[i]
                i1 = insts[i + 1]
                if constraint["direction"] == 'left_to_right':
                    model += model.var_by_name(f'{i0}_x') + model.var_by_name(f'{i0}_width') <= model.var_by_name(f'{i1}_x'), f'order_lr_{i0}_{i1}'
                elif constraint["direction"] == 'right_to_left':
                    model += model.var_by_name(f'{i0}_x') >= model.var_by_name(f'{i1}_x') + model.var_by_name(f'{i1}_width'), f'order_rl_{i0}_{i1}'
                elif constraint["direction"] == 'bottom_to_top':
                    model += model.var_by_name(f'{i0}_y') + model.var_by_name(f'{i0}_height') <= model.var_by_name(f'{i1}_y'), f'order_bt_{i0}_{i1}'
                elif constraint["direction"] == 'top_to_bottom':
                    model += model.var_by_name(f'{i0}_y') >= model.var_by_name(f'{i1}_y') + model.var_by_name(f'{i1}_height') , f'order_tb_{i0}_{i1}'

        elif constraint['constraint'] == "PlaceOnBoundary":
            # See the identical note in place_sequence_pair: never implemented,
            # was silently dead code, now at least visible.
            logging.warning(f'PlaceOnBoundary constraint is not implemented; ignoring: {constraint}')

        elif constraint['constraint'] == "NetPriority":
            nets = constraint['nets']
            weight = constraint['weight']
            for net in nets:
                net_priority[net] = weight

        elif constraint['constraint'] == "Align":
            instances = constraint['instances']
            line = constraint['line']
            supported_lines = {'h_bottom': 'lly', 'h_top': 'ury', 'v_left': 'llx', 'v_right': 'urx'}
            assert line in supported_lines, f'{line} not supported. Please choose among {supported_lines.keys()}'
            axis = supported_lines[line]
            i0 = instances[0]
            for i1 in instances[1:]:
                if line == 'h_bottom':
                    model += model.var_by_name(f'{i0}_y') == model.var_by_name(f'{i1}_y'), f'{i0}_{i1}_lly'
                elif line == 'h_top':
                    model += model.var_by_name(f'{i0}_y') + model.var_by_name(f'{i0}_height') == model.var_by_name(f'{i1}_y') + model.var_by_name(f'{i1}_height'), f'{i0}_{i1}_ury'
                elif line == 'v_left':
                    model += model.var_by_name(f'{i0}_x') == model.var_by_name(f'{i1}_x'), f'{i0}_{i1}_llx'
                elif line == 'v_right':
                    model += model.var_by_name(f'{i0}_x') + model.var_by_name(f'{i0}_width') == model.var_by_name(f'{i1}_x') + model.var_by_name(f'{i1}_width'), f'{i0}_{i1}_urx'

        elif constraint['constraint'] == "SymmetricBlocks":
            pairs = constraint['pairs']
            (axis, orth, dim, dim_orth) = ('x', 'y', 'width', 'height') if constraint['direction'] == 'V' else ('y', 'x', 'height', 'width')
            symmetry_line = model.add_var(name=f'symm_{symmctr}', lb=0, ub=upper_bound)
            symmctr += 1
            for pair in pairs:
                if len(pair) == 1:
                    model += (2 * model.var_by_name(f'{pair[0]}_{axis}') + model.var_by_name(f'{pair[0]}_{dim}')) == 2 * symmetry_line, f'symm_{pair[0]}_{ctr}'
                else:
                    model += model.var_by_name(f'{pair[0]}_f{axis}') + model.var_by_name(f'{pair[1]}_f{axis}') == 1
                    model += 2 * model.var_by_name(f'{pair[0]}_{axis}') + model.var_by_name(f'{pair[0]}_{dim}') + \
                             2 * model.var_by_name(f'{pair[1]}_{axis}') + model.var_by_name(f'{pair[1]}_{dim}') == \
                             4*symmetry_line, f'symm_{pair[0]}_{pair[1]}_{ctr}'
                    model += 2 * model.var_by_name(f'{pair[0]}_{orth}') + model.var_by_name(f'{pair[0]}_{dim_orth}') == 2 * model.var_by_name(f'{pair[1]}_{orth}') + model.var_by_name(f'{pair[1]}_{dim_orth}'), f'symm_1_{pair[0]}_{pair[1]}_{ctr}'
            ctr += 1

    for i in range(len(instance_names)):
        insti = instance_names[i]
        xi, yi, wi, hi = model.var_by_name(f'{insti}_x'), model.var_by_name(f'{insti}_y'), model.var_by_name(f'{insti}_width'), model.var_by_name(f'{insti}_height')
        for j in range(i + 1, len(instance_names)):
            instj = instance_names[j]
            if (insti, instj) in orderpairs: continue
            xj, yj, wj, hj = model.var_by_name(f'{instj}_x'), model.var_by_name(f'{instj}_y'), model.var_by_name(f'{instj}_width'), model.var_by_name(f'{instj}_height')
            t1 = model.add_var(name=f't1_{insti}_{instj}', var_type=mip.BINARY)
            t2 = model.add_var(name=f't2_{insti}_{instj}', var_type=mip.BINARY)
            sx = spreadx[(insti, instj)]
            sy = spready[(insti, instj)]
            model += xi + wi + sx - xj - maxW * t1 - maxH * t2 <= 0, f'{insti}_{instj}_x_nooverlap'
            model += xj + wj + (sx - maxW) - xi + maxW * t1 - maxH * t2 <= 0, f'{instj}_{insti}_x_nooverlap'
            model += yi + hi + (sy - maxH) - yj - maxW * t1 + maxH * t2 <= 0, f'{insti}_{instj}_y_nooverlap'
            model += yj + hj + (sy - maxW - maxH) - yi + maxW * t1 + maxH * t2 <= 0, f'{instj}_{insti}_y_nooverlap'


    hpwl_ub = max(1, round(2 * upper_bound * sum(net_priority.get(n, 1) for n in nets))) if nets else 1
    model.add_var(name='HPWL', lb=0, ub=hpwl_ub)
    if nets:
        for net_name, inst_pins in nets.items():
            hpwlvars = [model.add_var(name=f'{net_name}_{coord}') for coord in ['llx', 'lly', 'urx', 'ury']]
            for ipin in inst_pins:
                curr_inst_pins = instance_pins_all[ipin[0]]
                # instance_sizes_all[name][i] is [width, height, llx, lly]: pin
                # rects are stored in the template's own local frame, which need
                # not start at (0,0), so they must be measured from that frame's
                # lower-left corner (llx, lly), not from coordinate zero.
                curr_inst_sizes = instance_sizes_all[ipin[0]]
                if len(curr_inst_pins) > 1:
                    model += hpwlvars[0] <= model.var_by_name(f'{ipin[0]}_x') +\
                             mip.xsum([(curr_inst_pins[i][ipin[1]][0] - curr_inst_sizes[i][2]) * model.var_by_name(f'{ipin[0]}_sel_{i}') for i in range(len(curr_inst_pins)) if (ipin[1] in curr_inst_pins[i])]), f'hpwl_{net_name}_{ipin[0]}_{ipin[1]}_llx'
                    model += hpwlvars[1] <= model.var_by_name(f'{ipin[0]}_y') +\
                             mip.xsum([(curr_inst_pins[i][ipin[1]][1] - curr_inst_sizes[i][3]) * model.var_by_name(f'{ipin[0]}_sel_{i}') for i in range(len(curr_inst_pins)) if (ipin[1] in curr_inst_pins[i])]), f'hpwl_{net_name}_{ipin[0]}_{ipin[1]}_lly'
                    model += hpwlvars[2] >= model.var_by_name(f'{ipin[0]}_x') +\
                             mip.xsum([(curr_inst_pins[i][ipin[1]][2] - curr_inst_sizes[i][2]) * model.var_by_name(f'{ipin[0]}_sel_{i}') for i in range(len(curr_inst_pins)) if (ipin[1] in curr_inst_pins[i])]), f'hpwl_{net_name}_{ipin[0]}_{ipin[1]}_urx'
                    model += hpwlvars[3] >= model.var_by_name(f'{ipin[0]}_y') +\
                             mip.xsum([(curr_inst_pins[i][ipin[1]][3] - curr_inst_sizes[i][3]) * model.var_by_name(f'{ipin[0]}_sel_{i}') for i in range(len(curr_inst_pins)) if (ipin[1] in curr_inst_pins[i])]), f'hpwl_{net_name}_{ipin[0]}_{ipin[1]}_ury'
                    if not any(ipin[1] in curr_inst_pins[i] for i in range(len(curr_inst_pins))):
                        logging.warning(f'Pin {ipin[1]!r} of instance {ipin[0]!r} (net {net_name!r}) not found on '
                                         f'any variant; approximating its position as the instance origin')
                elif len(curr_inst_pins) == 1:
                    if ipin[1] in curr_inst_pins[0]:
                      llx0, lly0 = curr_inst_sizes[0][2], curr_inst_sizes[0][3]
                      px = curr_inst_pins[0][ipin[1]]
                      model += hpwlvars[0] <= model.var_by_name(f'{ipin[0]}_x') + (px[0] - llx0), f'hpwl_{net_name}_{ipin[0]}_{ipin[1]}_llx'
                      model += hpwlvars[1] <= model.var_by_name(f'{ipin[0]}_y') + (px[1] - lly0), f'hpwl_{net_name}_{ipin[0]}_{ipin[1]}_lly'
                      model += hpwlvars[2] >= model.var_by_name(f'{ipin[0]}_x') + (px[2] - llx0), f'hpwl_{net_name}_{ipin[0]}_{ipin[1]}_urx'
                      model += hpwlvars[3] >= model.var_by_name(f'{ipin[0]}_y') + (px[3] - lly0), f'hpwl_{net_name}_{ipin[0]}_{ipin[1]}_ury'
                    else:
                      logging.warning(f'Pin {ipin[1]!r} of instance {ipin[0]!r} (net {net_name!r}) not found on '
                                       f'its template; approximating its position as the instance origin')
        model += mip.xsum(net_priority.get(net_name, 1) * model.var_by_name(f'{net_name}_ur{axis}') for net_name in nets for axis in ['x', 'y']) - mip.xsum(net_priority.get(net_name, 1) * model.var_by_name(f'{net_name}_ll{axis}') for net_name in nets for axis in ['x', 'y']) == model.var_by_name('HPWL'), f'HPWL'

    else:
        model += model.var_by_name('HPWL') == 0

    # Minimize the perimeter of the bounding box and normalized HPWL
    scale_hpwl = 1/len(nets) if nets else 1

    model.objective = mip.xsum([model.var_by_name('W'), model.var_by_name('H'), scale_hpwl * model.var_by_name('HPWL')])

    model.write(f'{module["name"]}_ilp_formulation.lp')

    # Solve
    if time_limit is None:
        # Same per-block budget as place_using_cpsat's default, so the two
        # solvers get an equal time allowance and their solution quality is
        # directly comparable rather than confounded by different budgets.
        time_limit = 200.0 * max(1, len(instance_names))
    # The non-overlap rows are big-M with M = maxW/maxH (~1e5 database units):
    # at the default integer tolerance a separation binary of 0.99999 still
    # counts as 1 and leaves ~1 unit of slack -- two blocks 1 unit into each
    # other, and the overlap check below exit()ed.
    model.integer_tol = 1e-9
    if area_objective == 'area':
        # solve W*H in gurobipy, then pin every variable of this model to that
        # solution so the optimize() below just returns it and everything
        # after reads the result exactly as before
        sol = _gurobi_area_solution(model, scale_hpwl, time_limit)
        if sol is None:
            logging.warning(f'{module["name"]}: W*H objective unavailable (gurobipy); using W+H')
        else:
            for v in model.vars:
                if v.name in sol:
                    val = float(round(sol[v.name])) if v.var_type == mip.BINARY else sol[v.name]
                    v.lb = v.ub = val
    status = model.optimize(max_seconds_same_incumbent=min(60.0, time_limit), max_seconds=time_limit)
    if status == mip.OptimizationStatus.OPTIMAL:
        logging.debug(f'MIP optimal solution found for {module["name"]}: objective={model.objective_value}')
    elif status == mip.OptimizationStatus.FEASIBLE:
        gap = abs(model.objective_value - model.objective_bound) / max(abs(model.objective_value), 1.0) * 100
        logging.warning(f'MIP hit its {time_limit:.0f}s time limit for {module["name"]} '
                         f'({len(instance_names)} instances) before proving optimality: '
                         f'incumbent objective={model.objective_value:.0f}, best bound={model.objective_bound:.0f} '
                         f'(gap={gap:.2f}%)')
    else:
        logging.debug(f'No solution to ILP for {module["name"]}')
        return False

    if status == mip.OptimizationStatus.OPTIMAL or status == mip.OptimizationStatus.FEASIBLE:
        if model.verbose:
            logging.debug('Solution:')
            for v in model.vars:
                logging.debug(f'\t{v.name} {v.x}')
            logging.debug(f'Number of solutions: {model.num_solutions}')

    block_variant = [0] * len(instance_names)
    for i, name in enumerate(instance_names):
        if len(instance_sizes_all[name]) > 1:
            for j in range(len(instance_sizes_all[name])):
                if model.var_by_name(f'{name}_sel_{j}').x > 0.5:
                    block_variant[i] = j
                    break

    # Extract solution
    transformations = dict()
    for i, name in enumerate(instance_names):
        fx = model.var_by_name(f'{name}_fx').x > 0.5
        fy = model.var_by_name(f'{name}_fy').x > 0.5
        width, height, llx, lly = instance_sizes_all[name][block_variant[i]][:4]
        bbox = (llx, lly, llx + width, lly + height)
        transformations[name] = transformation_for(
            bbox, model.var_by_name(f'{name}_x').x, model.var_by_name(f'{name}_y').x, fx, fy)
    # overlap checker
    for inst0 in instance_map.keys():
        r0 = [model.var_by_name(f'{inst0}_x').x, model.var_by_name(f'{inst0}_y').x,
        model.var_by_name(f'{inst0}_width').x, model.var_by_name(f'{inst0}_height').x]
        r0 = [round(i) for i in r0]
        r0 = [r0[0], r0[1], r0[0] + r0[2], r0[1] + r0[3]]
        for inst1 in instance_map.keys():
            if inst0 == inst1: continue
            r1 = [model.var_by_name(f'{inst1}_x').x, model.var_by_name(f'{inst1}_y').x,
            model.var_by_name(f'{inst1}_width').x, model.var_by_name(f'{inst1}_height').x]
            r1 = [round(i) for i in r1]
            r1 = [r1[0], r1[1], r1[0] + r1[2], r1[1] + r1[3]]
            if r0[2] > r1[0] and r0[0] < r1[2] and r0[3] > r1[1] and r0[1] < r1[3]:
                logging.error(f'Blocks {inst0} {inst1} {r0} {r1} overlap')
                exit()

    w = round(model.var_by_name('W').x)
    h = round(model.var_by_name('H').x)
    hyper_params = HyperParameters()
    solution = {
        'cost': (w*h + model.var_by_name('HPWL').x * hyper_params.LAMBDA),
        'width': w,
        'height': h,
        'area': w*h,
        'hpwl': model.var_by_name('HPWL').x / scale_hpwl,
        'transformations': transformations,
        'model': model,
        'block_variant': block_variant
    }
    return solution


def place_using_cpsat(constraints, instance_map, module, nets, instance_sizes_all, instance_pins_all, scale_factor,
                       time_limit=None, initial_hint=None, random_seed=0, area_slack=0.0):
    try:
        from ortools.sat.python import cp_model
    except ImportError as e:
        raise ImportError(
            'Failed to import ortools.sat.python.cp_model. On this machine a system-wide '
            'libortools.so can shadow the pip wheel\'s own bundled library; try: '
            'LD_LIBRARY_PATH=$(python3 -c "import ortools,os;print(os.path.join(os.path.dirname(ortools.__file__),\'.libs\'))")'
            ' python3 ' + __file__ + ' ...') from e

    model = cp_model.CpModel()

    maxW = sum([max([wh[0] for wh in v]) for k, v in instance_sizes_all.items()])
    maxH = sum([max([wh[1] for wh in v]) for k, v in instance_sizes_all.items()])
    upper_bound = max(maxW, maxH, 1)

    def newvar(name, lb=0, ub=upper_bound):
        return model.NewIntVar(lb, ub, name)

    W = newvar('W')
    H = newvar('H')

    instance_names = list(instance_map.keys())
    x, y, width, height = {}, {}, {}, {}
    xend, yend = {}, {}
    fx, fy = {}, {}
    sel_vars = {}

    for name in instance_names:
        x[name] = newvar(f'{name}_x')
        y[name] = newvar(f'{name}_y')
        width[name] = newvar(f'{name}_width')
        height[name] = newvar(f'{name}_height')
        xend[name] = newvar(f'{name}_xend')
        yend[name] = newvar(f'{name}_yend')
        model.Add(xend[name] == x[name] + width[name])
        model.Add(yend[name] == y[name] + height[name])
        fx[name] = model.NewBoolVar(f'{name}_fx')
        fy[name] = model.NewBoolVar(f'{name}_fy')

        numvariants = len(instance_sizes_all[name])
        if numvariants > 1:
            sel_vars[name] = [model.NewBoolVar(f'{name}_sel_{i}') for i in range(numvariants)]
            model.Add(sum(sel_vars[name]) == 1)
            model.Add(width[name] == sum(instance_sizes_all[name][i][0] * sel_vars[name][i] for i in range(numvariants)))
            model.Add(height[name] == sum(instance_sizes_all[name][i][1] * sel_vars[name][i] for i in range(numvariants)))
        elif numvariants == 1:
            model.Add(width[name] == instance_sizes_all[name][0][0])
            model.Add(height[name] == instance_sizes_all[name][0][1])
        else:
            assert False, f'Num variants of {name} is 0'
        model.Add(xend[name] <= W)
        model.Add(yend[name] <= H)

    for group in _same_template_groups(constraints):
        group = [n for n in group if n in instance_map]
        if len(group) < 2:
            continue
        rep = group[0]
        nrep = len(instance_sizes_all[rep])
        if nrep <= 1:
            continue
        for other in group[1:]:
            nother = len(instance_sizes_all[other])
            assert nother == nrep, (
                f"SameTemplate group {group} has instances with different variant "
                f"counts ({rep}={nrep}, {other}={nother}); can't force a shared choice")
            for i in range(nrep):
                model.Add(sel_vars[rep][i] == sel_vars[other][i])

    net_priority = dict()
    symmctr = 0
    spreadx = defaultdict(int)
    spready = defaultdict(int)
    for constraint in constraints:
        if constraint['constraint'] == "Spread":
            instances = constraint['instances']
            distance = constraint['distance'] * scale_factor
            for i0, i1 in itertools.combinations(instances, 2):
                if constraint['direction'] == 'horizontal':
                    spreadx[(i0, i1)] = distance
                    spreadx[(i1, i0)] = distance
                elif constraint['direction'] == 'vertical':
                    spready[(i0, i1)] = distance
                    spready[(i1, i0)] = distance
    # PairGap: apart by the gap on SOME axis -- the solvers' non-overlap
    # disjunction already takes the x or the y spread, whichever separates
    for pair, gap in _pair_gaps(constraints, scale_factor).items():
        i0, i1 = sorted(pair)
        for a, b in ((i0, i1), (i1, i0)):
            spreadx[(a, b)] = max(spreadx[(a, b)], gap)
            spready[(a, b)] = max(spready[(a, b)], gap)

    for constraint in constraints:
        if constraint['constraint'] == "Boundary":
            if max_width := constraint['max_width'] if 'max_width' in constraint else False:
                model.Add(W <= max_width)
            if max_height := constraint['max_height'] if 'max_height' in constraint else False:
                model.Add(H <= max_height)

        elif constraint['constraint'] == "AspectRatio":
            # ratio_low <= W/H <= ratio_high, as integers: W * den >= num * H
            if constraint.get('ratio_low'):
                r = Fraction(constraint['ratio_low']).limit_denominator(100)
                model.Add(W * r.denominator >= r.numerator * H)
            if constraint.get('ratio_high'):
                r = Fraction(constraint['ratio_high']).limit_denominator(100)
                model.Add(W * r.denominator <= r.numerator * H)

        elif constraint['constraint'] == "Order":
            insts = constraint["instances"]
            for i in range(len(insts) - 1):
                i0 = insts[i]
                i1 = insts[i + 1]
                if constraint["direction"] == 'left_to_right':
                    model.Add(xend[i0] <= x[i1])
                elif constraint["direction"] == 'right_to_left':
                    model.Add(x[i0] >= xend[i1])
                elif constraint["direction"] == 'bottom_to_top':
                    model.Add(yend[i0] <= y[i1])
                elif constraint["direction"] == 'top_to_bottom':
                    model.Add(y[i0] >= yend[i1])

        elif constraint['constraint'] == "PlaceOnBoundary":
            logging.warning(f'PlaceOnBoundary constraint is not implemented; ignoring: {constraint}')

        elif constraint['constraint'] == "NetPriority":
            for net in constraint['nets']:
                net_priority[net] = constraint['weight']

        elif constraint['constraint'] == "Align":
            instances = constraint['instances']
            line = constraint['line']
            supported_lines = {'h_bottom', 'h_top', 'v_left', 'v_right'}
            assert line in supported_lines, f'{line} not supported. Please choose among {supported_lines}'
            i0 = instances[0]
            for i1 in instances[1:]:
                if line == 'h_bottom':
                    model.Add(y[i0] == y[i1])
                elif line == 'h_top':
                    model.Add(yend[i0] == yend[i1])
                elif line == 'v_left':
                    model.Add(x[i0] == x[i1])
                elif line == 'v_right':
                    model.Add(xend[i0] == xend[i1])

        elif constraint['constraint'] == "SymmetricBlocks":
            pairs = constraint['pairs']
            vertical = constraint['direction'] == 'V'
            pos, posend = (x, xend) if vertical else (y, yend)
            opos, oposend = (y, yend) if vertical else (x, xend)
            symmetry_line = newvar(f'symm_{symmctr}')
            symmctr += 1
            for pair in pairs:
                if len(pair) == 1:
                    model.Add(pos[pair[0]] + posend[pair[0]] == 2 * symmetry_line)
                else:
                    fax = fx if vertical else fy
                    model.Add(fax[pair[0]] + fax[pair[1]] == 1)
                    model.Add(pos[pair[0]] + posend[pair[0]] + pos[pair[1]] + posend[pair[1]] == 4 * symmetry_line)
                    model.Add(opos[pair[0]] + oposend[pair[0]] == opos[pair[1]] + oposend[pair[1]])

    x_intervals = [model.NewIntervalVar(x[name], width[name], xend[name], f'{name}_xiv') for name in instance_names]
    y_intervals = [model.NewIntervalVar(y[name], height[name], yend[name], f'{name}_yiv') for name in instance_names]
    model.AddNoOverlap2D(x_intervals, y_intervals)

    if initial_hint:
        for name, (hx, hy) in initial_hint.items():
            if name in x:
                model.AddHint(x[name], int(hx))
                model.AddHint(y[name], int(hy))

    spread_pairs = set(spreadx.keys()) | set(spready.keys())
    seen_pairs = set()
    for (i0, i1) in spread_pairs:
        if (i1, i0) in seen_pairs:
            continue
        seen_pairs.add((i0, i1))
        sx = spreadx.get((i0, i1), 0)
        sy = spready.get((i0, i1), 0)
        b_left = model.NewBoolVar(f'spread_{i0}_{i1}_left')
        b_right = model.NewBoolVar(f'spread_{i0}_{i1}_right')
        b_below = model.NewBoolVar(f'spread_{i0}_{i1}_below')
        b_above = model.NewBoolVar(f'spread_{i0}_{i1}_above')
        model.Add(xend[i0] + sx <= x[i1]).OnlyEnforceIf(b_left)
        model.Add(xend[i1] + sx <= x[i0]).OnlyEnforceIf(b_right)
        model.Add(yend[i0] + sy <= y[i1]).OnlyEnforceIf(b_below)
        model.Add(yend[i1] + sy <= y[i0]).OnlyEnforceIf(b_above)
        model.AddBoolOr([b_left, b_right, b_below, b_above])

    hpwl_ub = max(1, round(2 * upper_bound * sum(net_priority.get(n, 1) for n in nets))) if nets else 1
    HPWL = newvar('HPWL', ub=hpwl_ub)
    if nets:
        net_llx, net_lly, net_urx, net_ury = {}, {}, {}, {}
        for net_name in nets:
            net_llx[net_name] = newvar(f'{net_name}_llx')
            net_lly[net_name] = newvar(f'{net_name}_lly')
            net_urx[net_name] = newvar(f'{net_name}_urx')
            net_ury[net_name] = newvar(f'{net_name}_ury')

        for net_name, inst_pins in nets.items():
            for ipin in inst_pins:
                curr_inst_pins = instance_pins_all[ipin[0]]
                curr_inst_sizes = instance_sizes_all[ipin[0]]
                if len(curr_inst_pins) > 1:
                    xsel = sel_vars[ipin[0]]
                    idxs = [i for i in range(len(curr_inst_pins)) if ipin[1] in curr_inst_pins[i]]
                    model.Add(net_llx[net_name] <= x[ipin[0]] + sum((curr_inst_pins[i][ipin[1]][0] - curr_inst_sizes[i][2]) * xsel[i] for i in idxs))
                    model.Add(net_lly[net_name] <= y[ipin[0]] + sum((curr_inst_pins[i][ipin[1]][1] - curr_inst_sizes[i][3]) * xsel[i] for i in idxs))
                    model.Add(net_urx[net_name] >= x[ipin[0]] + sum((curr_inst_pins[i][ipin[1]][2] - curr_inst_sizes[i][2]) * xsel[i] for i in idxs))
                    model.Add(net_ury[net_name] >= y[ipin[0]] + sum((curr_inst_pins[i][ipin[1]][3] - curr_inst_sizes[i][3]) * xsel[i] for i in idxs))
                    if not idxs:
                        logging.warning(f'Pin {ipin[1]!r} of instance {ipin[0]!r} (net {net_name!r}) not found on '
                                         f'any variant; approximating its position as the instance origin')
                elif len(curr_inst_pins) == 1:
                    if ipin[1] in curr_inst_pins[0]:
                        llx0, lly0 = curr_inst_sizes[0][2], curr_inst_sizes[0][3]
                        px = curr_inst_pins[0][ipin[1]]
                        model.Add(net_llx[net_name] <= x[ipin[0]] + (px[0] - llx0))
                        model.Add(net_lly[net_name] <= y[ipin[0]] + (px[1] - lly0))
                        model.Add(net_urx[net_name] >= x[ipin[0]] + (px[2] - llx0))
                        model.Add(net_ury[net_name] >= y[ipin[0]] + (px[3] - lly0))
                    else:
                        logging.warning(f'Pin {ipin[1]!r} of instance {ipin[0]!r} (net {net_name!r}) not found on '
                                         f'its template; approximating its position as the instance origin')

        model.Add(HPWL == sum(net_priority.get(n, 1) * (net_urx[n] + net_ury[n] - net_llx[n] - net_lly[n]) for n in nets))
    else:
        model.Add(HPWL == 0)

    area = model.NewIntVar(0, upper_bound * upper_bound, 'area')
    model.AddMultiplicationEquality(area, [W, H])

    if time_limit is None:
        time_limit = 100.0 * max(1, len(instance_names))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 8
    if random_seed is not None:
        solver.parameters.random_seed = random_seed

    model.Minimize(area)
    solver.parameters.max_time_in_seconds = time_limit
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        logging.debug(f'No solution to CP-SAT model for {module["name"]} (area pass)')
        return False
    area_status, best_area = status, solver.Value(area)
    if area_status == cp_model.FEASIBLE:
        bound = solver.BestObjectiveBound()
        gap = abs(best_area - bound) / max(abs(best_area), 1.0) * 100
        logging.warning(f'CP-SAT hit its {time_limit * 0.6:.0f}s area-pass time limit for {module["name"]} '
                         f'({len(instance_names)} instances) before proving optimality: '
                         f'incumbent area={best_area}, best bound={bound:.0f} (gap={gap:.2f}%)')

    model.ClearHints()
    for v in list(x.values()) + list(y.values()) + list(fx.values()) + list(fy.values()):
        model.AddHint(v, solver.Value(v))
    for svs in sel_vars.values():
        for v in svs:
            model.AddHint(v, solver.Value(v))

    # area_slack (default 0.0, unchanged behaviour): let the HPWL pass trade a
    # bounded fraction of area back for shorter/fewer-hop wires on the nets
    # that matter electrically (idea: CP-SAT's area-first pass squeezes
    # critical nets -- e.g. ring_vco's oscillator core lost 20-50% frequency
    # to parasitic RC at its area-optimal packing).
    area_cap = best_area + round(best_area * area_slack) if area_slack else best_area
    model.Add(area <= area_cap)
    model.Minimize(HPWL)
    solver.parameters.max_time_in_seconds = time_limit
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        logging.debug(f'HPWL pass found nothing for {module["name"]}; re-solving for area alone to recover')
        model.Minimize(area)
        status = solver.Solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            logging.debug(f'No solution to CP-SAT model for {module["name"]} (recovery pass)')
            return False
    elif status == cp_model.FEASIBLE:
        obj = solver.ObjectiveValue()
        bound = solver.BestObjectiveBound()
        gap = abs(obj - bound) / max(abs(obj), 1.0) * 100
        logging.warning(f'CP-SAT hit its {time_limit * 0.4:.0f}s HPWL-pass time limit for {module["name"]} '
                         f'({len(instance_names)} instances) before proving optimality: '
                         f'incumbent HPWL={obj:.0f}, best bound={bound:.0f} (gap={gap:.2f}%)')
    else:
        logging.debug(f'CP-SAT optimal solution found for {module["name"]}: area={solver.Value(area)}')

    block_variant = [0] * len(instance_names)
    for i, name in enumerate(instance_names):
        if len(instance_sizes_all[name]) > 1:
            for j, v in enumerate(sel_vars[name]):
                if solver.Value(v):
                    block_variant[i] = j
                    break

    transformations = dict()
    for i, name in enumerate(instance_names):
        flip_x = bool(solver.Value(fx[name]))
        flip_y = bool(solver.Value(fy[name]))
        w_, h_, llx, lly = instance_sizes_all[name][block_variant[i]][:4]
        bbox = (llx, lly, llx + w_, lly + h_)
        transformations[name] = transformation_for(bbox, solver.Value(x[name]), solver.Value(y[name]), flip_x, flip_y)

    rects = {name: (solver.Value(x[name]), solver.Value(y[name]),
                     solver.Value(x[name]) + solver.Value(width[name]),
                     solver.Value(y[name]) + solver.Value(height[name])) for name in instance_names}
    for inst0 in instance_names:
        r0 = rects[inst0]
        for inst1 in instance_names:
            if inst0 == inst1:
                continue
            r1 = rects[inst1]
            if r0[2] > r1[0] and r0[0] < r1[2] and r0[3] > r1[1] and r0[1] < r1[3]:
                logging.error(f'Blocks {inst0} {inst1} {r0} {r1} overlap')
                exit()

    w_final = solver.Value(W)
    h_final = solver.Value(H)
    hpwl_final = solver.Value(HPWL)
    hyper_params = HyperParameters()
    solution = {
        'cost': (w_final * h_final + hpwl_final * hyper_params.LAMBDA),
        'width': w_final,
        'height': h_final,
        'area': w_final * h_final,
        'hpwl': hpwl_final,
        'transformations': transformations,
        'model': model,
        'block_variant': block_variant,
    }
    return solution

def accept(delC, T):
    if delC <= 0: return True
    return random.random() < numpy.exp(-delC/T)


class block_enumerator:
    def __init__(self, constraints, instance_map, variant_counts_map, max_variants):
        # Group instances that should use the same concrete template
        self.groups = list()
        self.variant_counts = list()
        grouped_instances = set()
        reverse_map = {v: k for k, v in instance_map.items()}
        for constraint in constraints:
            if constraint['constraint'] == "SameTemplate":
                set_of_instances = set([instance_map[i] for i in constraint["instances"]])
                grouped_instances = set.union(grouped_instances, set_of_instances)
                group_exists = False
                for i, group in enumerate(self.groups):
                    if set.intersection(set_of_instances, group):
                        self.groups[i] = set.union(set_of_instances, group)
                        group_exists = True
                        break
                if not group_exists:
                    self.groups.append(set_of_instances)
        # Create groups for isolated instances
        for instance in instance_map.keys():
            if instance not in grouped_instances:
                self.groups.append({instance_map[instance]})
        # Get variants count for each group
        for i, group in enumerate(self.groups):
            for instance in group:  # get an instance from the set
                break
            self.variant_counts.append(variant_counts_map[reverse_map[instance]])
        self.multi_variants = [i for i,v in enumerate(self.variant_counts) if v > 1]
        assert(len(self.groups) == len(self.variant_counts))
        self.current_group_variant = [0] * len(self.groups)
        self.current_variant = [0] * len(instance_map)

    def variants_available(self):
        return len(self.multi_variants) > 0

    def get_random_variant(self):
        if len(self.multi_variants) == 0:
            return tuple(self.current_variant)
        s = random.choice(self.multi_variants)
        ch = random.randint(0, self.variant_counts[s] - 1)
        while ch == self.current_group_variant[s]:
            ch = random.randint(0, self.variant_counts[s] - 1)
        for i in self.groups[s]:
            self.current_variant[i] = ch
        max_variant = [0] * len(self.current_variant)
        for i, g in enumerate(self.groups):
            for inst in g:
                max_variant[inst] = self.variant_counts[i]
        return tuple(self.current_variant)

def perturb(sp, bv, benumerator):
    seq_pair = [list(sp[0]), list(sp[1])]
    block_variant = copy.deepcopy(bv)
    if len(seq_pair) <= 1: return (tuple(seq_pair[0]), tuple(seq_pair[1])), block_variant
    s = random.randint(0, 2) if benumerator.variants_available() else random.randint(0, 1)
    if s <= 1:
        i = random.randint(0, len(seq_pair[0]) - 1)
        j = random.randint(0, len(seq_pair[0]) - 1)
        while j == i:
            j = random.randint(0, len(seq_pair[0]) - 1)
        pi, pj = seq_pair[0][i], seq_pair[0][j]
        seq_pair[0][i], seq_pair[0][j] = seq_pair[0][j], seq_pair[0][i]
        if s == 1:
            i, j = seq_pair[1].index(pi), seq_pair[1].index(pj)
            seq_pair[1][i], seq_pair[1][j] = seq_pair[1][j], seq_pair[1][i]
    elif s == 2:
        block_variant = benumerator.get_random_variant()
    return (tuple(seq_pair[0]), tuple(seq_pair[1])), block_variant

class solution_array():
    def __init__(self, N):
        self.slist = list()
        self.N = N

    def append(self, solution):
        bisect.insort(self.slist, solution, key=lambda x:x['cost'])
        self.slist = self.slist[0:self.N]

    def array(self):
        return self.slist

def get_all_instances_pins_nets(reverse_instance_map, variant_map, instances, module):
    instance_sizes = dict()
    instance_pins = dict()
    nets = defaultdict(list)
    for idx in range(len(reverse_instance_map)):
        instance_name = reverse_instance_map[idx]
        sizes = list()
        pindicts = list()
        for ct in variant_map[instances[instance_name][ATN]]:
            bbox = ct['bbox']
            sizes.append([bbox[2] - bbox[0], bbox[3] - bbox[1], bbox[0], bbox[1]])
            pindicts.append(ct['pin_bbox'])
        instance_sizes[instance_name] = sizes
        instance_pins[instance_name] = pindicts

        for formal_actual in instances[instance_name]['fa_map']:
            formal, actual = formal_actual['formal'], formal_actual['actual']
            if 'global_signals' not in module or actual not in module['global_signals']:
                nets[actual].append((instance_name, formal))
    return instance_sizes, instance_pins, nets

def get_instances_wires(block_variant, reverse_instance_map, variant_map, instances, module):
    instance_sizes = dict()
    wires = defaultdict(list)
    for idx, selected in enumerate(block_variant):
        instance_name = reverse_instance_map[idx]
        concrete_template = variant_map[instances[instance_name][ATN]][selected]
        bbox = concrete_template['bbox']
        instance_sizes[instance_name] = [bbox[2] - bbox[0], bbox[3] - bbox[1], bbox[0], bbox[1]]

        for formal_actual in instances[instance_name]['fa_map']:
            formal, actual = formal_actual['formal'], formal_actual['actual']
            if 'global_signals' not in module or actual not in module['global_signals']:
                if formal in concrete_template['pin_bbox']:
                    wires[actual].append((instance_name, tuple(x for x in concrete_template['pin_bbox'][formal])))
                else:
                    logging.warning(f'Pin {formal!r} of instance {instance_name!r} (net {actual!r}) not found '
                                     f'on template {concrete_template.get("concrete_name")!r}; excluding it '
                                     f'from wirelength')
    return instance_sizes, wires


def _box_packer_hint(instance_map, instance_sizes_all, n_iters=600, sa_seed=1):
    import box_packer as bp

    names = list(instance_map.keys())
    boxes = [(int(instance_sizes_all[n][0][0]), int(instance_sizes_all[n][0][1])) for n in names]
    total_area = sum(w * h for w, h in boxes)
    max_w = max(w for w, h in boxes)
    bin_w = max(int(total_area ** 0.5 * 1.2), max_w + 1)
    _, packer, _, _ = bp.simulated_annealing_pack(
        boxes, bin_w=bin_w, n_iters=n_iters, allow_rotation=False, sa_seed=sa_seed)
    ok, bad = bp.check_no_overlaps(packer.placed)
    if not ok:
        logging.warning(f'box_packer produced an overlapping packing ({bad}); no hint applied')
        return None
    return {names[idx]: (px, py) for (px, py, w, h, idx) in packer.placed}


def place_using_sequence_pairs(placement_data, module, enum_placer, solver='cpsat', enable_partitioning=False,
                                seed_cpsat_with_box_packer=False, area_slack=0.0, ilp_objective='perimeter'):

    hyper_params = HyperParameters()

    instances = {i['instance_name']: i for i in module['instances']}

    instance_map = dict()
    abstract_names = set()
    cnt = 0
    for instance in module['instances']:
        instance_map[instance['instance_name']] = cnt
        abstract_names.add(instance[ATN])
        cnt += 1
    assert cnt > 0, f'Module has no instances: {module}'

    reverse_instance_map = [None] * len(instance_map)
    for k, v in instance_map.items():
        reverse_instance_map[v] = k

    variant_map = defaultdict(list)
    for leaf in placement_data['leaves'] + placement_data['modules']:
        if leaf['abstract_name'] in abstract_names:
            variant_map[leaf['abstract_name']].append(leaf)

    variant_counts = dict()
    for instance in module['instances']:
        variant_counts[instance['instance_name']] = len(variant_map[instance[ATN]])

    netlist_json = {'modules': [module]}
    constraints = netlist_json['modules'][0]['constraints']

    sequence_pairs = enumerate_sequence_pairs(constraints, instance_map, hyper_params.max_sequence_pairs)
    block_variants = enumerate_block_variants(constraints, instance_map, variant_counts, hyper_params.max_block_variants)

    solutions = solution_array(hyper_params.max_solutions)

    if solver == 'cpsat':
        instance_sizes_all, instance_pins_all, nets = get_all_instances_pins_nets(reverse_instance_map, variant_map, instances, module)
        if enable_partitioning and hierarchy_partition.is_likely_hard(module):
            logging.info(f'{module["name"]}: routing through partitioned placement (hardness threshold met)')
            partitioned = hierarchy_partition.place_via_partition_tree(
                constraints, instance_map, module, nets, instance_sizes_all, instance_pins_all,
                placement_data['scale_factor'], placement_data, place_using_sequence_pairs,
                Transformation)
            if partitioned:
                solutions.append(partitioned)
            else:
                logging.warning(f'{module["name"]}: partitioned placement failed, '
                                 f'falling back to direct CP-SAT solve')
        if not solutions.array():
            logging.info("CP-SAT placer")
            cpsat_kwargs = {'area_slack': area_slack}
            if seed_cpsat_with_box_packer and len(instance_map) > 10:
                hint = _box_packer_hint(instance_map, instance_sizes_all)
                if hint:
                    cpsat_kwargs['initial_hint'] = hint
            pool = generate_variant_pool(place_using_cpsat, constraints, instance_map, module, nets,
                                          instance_sizes_all, instance_pins_all, placement_data['scale_factor'],
                                          shrink_seeds=(0, 1, 2), **cpsat_kwargs)
            if pool:
                for solution in pool:
                    solutions.append(solution)
            else:
                logging.error(f'CP-SAT found no solution for {module["name"]}')
                exit()

    elif enum_placer or (len(sequence_pairs) * len(block_variants) <= hyper_params.max_candidates): # enumerative placer
        logging.info("Enumerative placer")
        for block_variant, sequence_pair in itertools.islice(itertools.product(block_variants, sequence_pairs), hyper_params.max_candidates):

            instance_sizes, wires = get_instances_wires(block_variant, reverse_instance_map, variant_map, instances, module)
            solution = place_sequence_pair(constraints, instance_map, instance_sizes, sequence_pair, wires=wires, scale_factor=placement_data['scale_factor'])

            if solution:
                solution['block_variant'] = block_variant
                solutions.append(solution)
    else:
        logging.info("ILP placer")
        instance_sizes_all, instance_pins_all, nets = get_all_instances_pins_nets(reverse_instance_map, variant_map, instances, module)
        pool = generate_variant_pool(place_using_ilp, constraints, instance_map, module, nets,
                                      instance_sizes_all, instance_pins_all, placement_data['scale_factor'],
                                      area_objective=ilp_objective)
        if pool:
            for solution in pool:
                solutions.append(solution)
        else:
            logging.info("SA placer")
            assert(hyper_params.alpha < 1. and hyper_params.Tmin < hyper_params.Tmax)
            T = hyper_params.Tmax
            solution = False
            block_variant = [0] * len(instance_map)
            count = 0
            numfails = 0
            sp_enum = make_sequence_pair_enumerator(constraints, instance_map)
            sequence_pair = sp_enum.get_seq()
            while sequence_pair is not None and count < hyper_params.max_candidates:
                count += 1
                instance_sizes, wires = get_instances_wires(block_variant, reverse_instance_map, variant_map, instances, module)
                solution = place_sequence_pair(constraints, instance_map, instance_sizes, sequence_pair, wires=wires, scale_factor=placement_data['scale_factor'])
                if solution:
                    solution['block_variant'] = block_variant
                    solutions.append(solution)
                    logging.info(f'Found a legal sequence pair in {count} iterations')
                    break
                numfails += 1
                sequence_pair = sp_enum.get_seq()
            if not solution:
                logging.error('No sol found')
                exit()
            C = solution['cost'] if solution else 0
            minC = C

            numfails = 0
            reseed_every = 100
            fails_since_reseed = 0
            benumerator = block_enumerator(constraints, instance_map, variant_counts, hyper_params.max_block_variants)
            count = 0
            while T >= hyper_params.Tmin:
                for i in range(10):
                    if fails_since_reseed >= reseed_every:
                        seq_pair_n = sp_enum.get_seq()
                        if seq_pair_n is not None:
                            block_variant_n = block_variant
                            logging.info(f'{fails_since_reseed} consecutive infeasible perturbations; '
                                         f'reseeding from a fresh Z3 sequence pair')
                        else:
                            seq_pair_n, block_variant_n = perturb(sequence_pair, block_variant, benumerator)
                        fails_since_reseed = 0
                    else:
                        seq_pair_n, block_variant_n = perturb(sequence_pair, block_variant, benumerator)
                    instance_sizes_n, wires_n = get_instances_wires(block_variant_n, reverse_instance_map, variant_map, instances, module)
                    solution = place_sequence_pair(constraints, instance_map, instance_sizes_n, seq_pair_n, wires=wires_n, scale_factor=placement_data['scale_factor'])
                    if solution:
                        solution['block_variant'] = copy.deepcopy(block_variant_n)
                        solutions.append(solution)
                        Cnew = solution['cost']
                        if accept(Cnew - C, T):
                            C = Cnew
                            sequence_pair, block_variant = copy.deepcopy(seq_pair_n), copy.deepcopy(block_variant_n)
                            if minC >= Cnew:
                                minC = Cnew
                    else:
                        numfails += 1
                        fails_since_reseed += 1
                    count += 1
                    if count >= hyper_params.max_candidates:
                        break
                if count >= hyper_params.max_candidates:
                    break
                T = T * hyper_params.alpha
            logging.info(f'Number of infeasible ILPs : {numfails} out of {count}')

    assert len(solutions.array()) > 0, f'No placement solution found for {module["name"]}'

    for i, solution in enumerate(solutions.array()):
        new_module = copy.deepcopy(module)
        pin_bbox = dict()
        for instance in new_module['instances']:
            instance_name = instance['instance_name']
            instance['transformation'] = solution['transformations'][instance_name]
            variant_index = solution['block_variant'][instance_map[instance_name]]
            concrete_template = variant_map[instance[ATN]][variant_index]
            instance[CTN] = concrete_template['concrete_name']

            # Annotate bounding box of pins to the module
            for formal_actual in instance['fa_map']:
                formal, actual = formal_actual['formal'], formal_actual['actual']
                if 'global_signals' not in module or actual not in module['global_signals']:
                    if formal not in concrete_template['pin_bbox']:
                        logging.warning(f'Pin {formal!r} of instance {instance_name!r} (net {actual!r}) not '
                                         f'found on template {concrete_template.get("concrete_name")!r}; '
                                         f'excluding it from the exported pin bbox')
                        continue
                    rect = concrete_template['pin_bbox'][formal]
                    if not rect:
                        continue
                    rect = Transformation(
                        instance['transformation']['oX'],
                        instance['transformation']['oY'],
                        instance['transformation']['sX'],
                        instance['transformation']['sY']
                        ).hitRect(Rect(*rect)).canonical().toList()

                    if actual not in pin_bbox:
                        pin_bbox[actual] = [x for x in rect]
                    else:
                        pin_bbox[actual][0] = min(pin_bbox[actual][0], rect[0])
                        pin_bbox[actual][1] = min(pin_bbox[actual][1], rect[1])
                        pin_bbox[actual][2] = max(pin_bbox[actual][2], rect[2])
                        pin_bbox[actual][3] = max(pin_bbox[actual][3], rect[3])

        new_module['bbox'] = [0, 0, solution['width'], solution['height']]
        new_module['abstract_name'] = new_module['name']
        new_module['concrete_name'] = new_module['name'] + f'_{i}'
        new_module['pin_bbox'] = pin_bbox
        del new_module['name']

        placement_data['modules'].append(new_module)

        modules = {module['concrete_name']: module for module in placement_data['modules']}
        leaves = {leaf['concrete_name']: leaf for leaf in placement_data['leaves']}

def compute_topoorder(modules, concrete_name, key='abstract_template_name'):
    found_modules, found_leaves = set(), set()
    order = list()

    def aux(cn):
        if cn in modules:
            found_modules.add(cn)
            for instance in modules[cn]['instances']:
                ctn = instance[key]
                if ctn not in found_modules and ctn not in found_leaves:
                    aux(ctn)
            order.append(cn)
        else:
            found_leaves.add(cn)
            order.append(cn)
    aux(concrete_name)

    return order, found_modules, found_leaves


def trim_placement_data(placement_data, top_level):

    modules = {module['concrete_name']: module for module in placement_data['modules']}

    top_concrete_names = [module['concrete_name'] for module in placement_data['modules'] if module['abstract_name'] == top_level]
    all_modules_leaves = set()
    for concrete_name in top_concrete_names:
        _, found_modules, found_leaves = compute_topoorder(modules, concrete_name, key='concrete_template_name')
        all_modules_leaves.update(found_modules)
        all_modules_leaves.update(found_leaves)

    new_placement_data = {'leaves': list(), 'modules': list()}
    for key in ['leaves', 'modules']:
        new_placement_data[key] = [x for x in placement_data[key] if x['concrete_name'] in all_modules_leaves]
        for elem in new_placement_data[key]:
            if 'global_signals' in elem:
                elem['global_signals'] = list(elem['global_signals'])
    new_placement_data['scale_factor'] = placement_data['scale_factor']

    return new_placement_data


def propagate_down_global_signals(modules: dict, module_name: str, global_signals: set):
    GS = 'global_signals'
    if GS in modules[module_name]:
        modules[module_name][GS].update(global_signals)
    else:
        modules[module_name][GS] = set(global_signals)
    for instance in modules[module_name]['instances']:
        sub_module_name = instance['abstract_template_name']
        if sub_module_name in modules:
            signals_to_propagate = set()
            for formal_actual in instance['fa_map']:
                formal = formal_actual['formal']
                actual = formal_actual['actual']
                if actual in global_signals and formal not in modules[sub_module_name].get(GS, set()):
                    signals_to_propagate.add(formal)
            if signals_to_propagate:
                propagate_down_global_signals(modules, sub_module_name, signals_to_propagate)


def pythonic_placer(top_level, input_data, enum_placer=True, scale_factor=1, solver='cpsat', enable_partitioning=False,
                     seed_cpsat_with_box_packer=False, area_slack=0.0, ilp_objective='perimeter'):

    placement_data = dict()
    placement_data['modules'] = list()
    placement_data['leaves'] = list()
    placement_data['scale_factor'] = scale_factor
    for leaf in input_data['leaves']:
        # Calculate a bounding box for each pin for HPWL calculation
        pin_bbox = dict()
        for term in leaf['terminals']:
            if term['netType'] == 'pin':
                net_name = term['netName']
                if net_name not in pin_bbox:
                    pin_bbox[net_name] = [x for x in term['rect']]
                else:
                    pin_bbox[net_name][0] = min(pin_bbox[net_name][0], term['rect'][0])
                    pin_bbox[net_name][1] = min(pin_bbox[net_name][1], term['rect'][1])
                    pin_bbox[net_name][2] = max(pin_bbox[net_name][2], term['rect'][2])
                    pin_bbox[net_name][3] = max(pin_bbox[net_name][3], term['rect'][3])

        placement_data['leaves'].append({
            'abstract_name': leaf['abstract_template_name'],
            'concrete_name': leaf['concrete_template_name'],
            'constraints': leaf['constraints'],
            'bbox': leaf['bbox'],
            'terminals': leaf['terminals'],
            'pin_bbox': pin_bbox})

    modules = {module['name']: module for module in input_data['modules']}
    topological_order, found_modules, _ = compute_topoorder(modules, top_level)

    # Propagate power pins down the modules
    if global_signals := {x['actual'] for x in input_data['global_signals']}:
        propagate_down_global_signals(modules, top_level, global_signals)

    for name in topological_order:
        if name not in found_modules:
            continue

        # Select and call placement algorithm here
        logging.info(f'Placing {name}')
        place_using_sequence_pairs(placement_data, modules[name], enum_placer, solver=solver,
                                    enable_partitioning=enable_partitioning,
                                    seed_cpsat_with_box_packer=seed_cpsat_with_box_packer,
                                    area_slack=area_slack, ilp_objective=ilp_objective)

#check_placement(VerilogJsonTop.parse_obj(placement_data), scale_factor)

    # Trim unused modules and leaves
    placement_data = trim_placement_data(placement_data, top_level)

    return placement_data

def draw_placement(placement_data, module_name):
    leaves = {x['concrete_name']: x for x in placement_data['leaves']}
    modules = {x['concrete_name']: x for x in placement_data['modules']}
    module = modules[module_name]

    colorscale = px.colors.qualitative.Alphabet

    fig = go.Figure()
    fig.update_xaxes(range=[0, max(module['bbox'])])
    fig.update_yaxes(range=[0, max(module['bbox'])])

    # Add shapes
    x_lst = list()
    y_lst = list()
    n_lst = list()

    i = 0
    for instance in module['instances']:
        concrete_name = instance['concrete_template_name']

        if concrete_name in leaves:
            bbox = leaves[concrete_name]['bbox']
        elif concrete_name in modules:
            bbox = modules[concrete_name]['bbox']
        else:
            assert False

        bbox = Transformation( instance['transformation']['oX'], instance['transformation']['oY'],
            instance['transformation']['sX'], instance['transformation']['sY']).hitRect(Rect(*bbox)).canonical().toList()

        llx, lly, urx, ury = bbox

        color = colorscale[i % len(colorscale)]
        fig.add_shape(type="rect", x0=llx, y0=lly, x1=urx, y1=ury, line=dict(color="RoyalBlue", width=3), fillcolor=color)
        i += 1
        x_lst.append((llx+urx)/2)
        y_lst.append((lly+ury)/2)
        n_lst.append(f"{instance['instance_name']}")

    fig.update_shapes(opacity=0.5, xref="x", yref="y")

    # Add labels
    fig.add_trace(go.Scatter(x=x_lst, y=y_lst, text=n_lst, mode="text", textfont=dict(color="black", size=24)))

    fig.show()


def _collect_hierarchy_levels(top_name, modules):
    seen = set()
    queue = [top_name]
    while queue:
        name = queue.pop()
        if name in seen or name not in modules:
            continue
        seen.add(name)
        for instance in modules[name]['instances']:
            child = instance['concrete_template_name']
            if child in modules and child not in seen:
                queue.append(child)
    return seen


def draw_placement_hierarchical(placement_data, module_name, output_html=None):
    leaves = {x['concrete_name']: x for x in placement_data['leaves']}
    modules = {x['concrete_name']: x for x in placement_data['modules']}
    if module_name not in modules:
        raise ValueError(f'{module_name!r} is not a placed module in this placement_data')

    levels = _collect_hierarchy_levels(module_name, modules)
    colorscale = px.colors.qualitative.Alphabet

    fig = go.Figure()
    trace_meta = []
    level_bbox = {}

    def instance_rect(instance):
        concrete_name = instance['concrete_template_name']
        if concrete_name in leaves:
            bbox = leaves[concrete_name]['bbox']
        elif concrete_name in modules:
            bbox = modules[concrete_name]['bbox']
        else:
            assert False, f'{concrete_name!r} is neither a leaf nor a module'
        return Transformation(
            instance['transformation']['oX'], instance['transformation']['oY'],
            instance['transformation']['sX'], instance['transformation']['sY']
            ).hitRect(Rect(*bbox)).canonical().toList()

    for level_name in levels:
        module = modules[level_name]
        level_bbox[level_name] = [float(v) for v in module['bbox']]
        visible = (level_name == module_name)

        x_lst, y_lst, n_lst = [], [], []
        for i, instance in enumerate(module['instances']):
            concrete_name = instance['concrete_template_name']
            llx, lly, urx, ury = instance_rect(instance)
            descendable = concrete_name in modules

            fig.add_trace(go.Scatter(
                x=[llx, urx, urx, llx, llx], y=[lly, lly, ury, ury, lly],
                fill='toself', mode='lines',
                line=dict(color='RoyalBlue', width=3),
                fillcolor=(colorscale[i % len(colorscale)] if descendable else 'lightgray'),
                opacity=0.5, hoverinfo='text',
                text=f"{instance['instance_name']} ({concrete_name})" + ('' if descendable else ' [leaf]'),
                visible=visible, showlegend=False))
            trace_meta.append({'kind': 'rect', 'level': level_name,
                                'instance': instance['instance_name'],
                                'target': concrete_name if descendable else None})

            x_lst.append((llx + urx) / 2)
            y_lst.append((lly + ury) / 2)
            n_lst.append(instance['instance_name'])

        fig.add_trace(go.Scatter(x=x_lst, y=y_lst, text=n_lst, mode='text',
                                  textfont=dict(color='black', size=16),
                                  visible=visible, showlegend=False))
        trace_meta.append({'kind': 'label', 'level': level_name, 'instance': None, 'target': None})

    top_bbox = level_bbox[module_name]
    fig.update_xaxes(range=[top_bbox[0], top_bbox[2]])
    fig.update_yaxes(range=[top_bbox[1], top_bbox[3]], scaleanchor='x', scaleratio=1)
    fig.update_layout(title=f'{module_name}  (click a box; + to descend, - to go up)')

    post_script = f"""
    (function() {{
        var gd = document.getElementsByClassName('plotly-graph-div')[0];
        var traceMeta = {json.dumps(trace_meta)};
        var levelBBox = {json.dumps(level_bbox)};
        var navStack = [{json.dumps(module_name)}];
        var selected = null;

        function renderLevel() {{
            var level = navStack[navStack.length - 1];
            var visible = traceMeta.map(function(m) {{ return m.level === level; }});
            var bbox = levelBBox[level];
            Plotly.update(gd, {{visible: visible}}, {{
                'xaxis.range': [bbox[0], bbox[2]],
                'yaxis.range': [bbox[1], bbox[3]],
                'title.text': navStack.join(' \\u203a ') + '  (click a box; + to descend, - to go up)'
            }});
            selected = null;
        }}

        gd.on('plotly_click', function(data) {{
            var pt = data.points[0];
            var m = traceMeta[pt.curveNumber];
            if (!m || m.kind !== 'rect') return;
            if (selected) {{
                Plotly.restyle(gd, {{'line.color': 'RoyalBlue', 'line.width': 3}}, [selected.traceIndex]);
            }}
            if (!m.target) {{ selected = null; return; }}
            Plotly.restyle(gd, {{'line.color': 'red', 'line.width': 5}}, [pt.curveNumber]);
            selected = {{traceIndex: pt.curveNumber, target: m.target}};
        }});

        document.addEventListener('keydown', function(ev) {{
            if (ev.key === '+' || ev.key === '=') {{
                if (selected && selected.target) {{
                    navStack.push(selected.target);
                    renderLevel();
                }}
            }} else if (ev.key === '-' || ev.key === '_') {{
                if (navStack.length > 1) {{
                    navStack.pop();
                    renderLevel();
                }}
            }}
        }});

        renderLevel();
    }})();
    """

    if output_html is None:
        output_html = f'{module_name}_hierarchy.html'
    fig.write_html(output_html, include_plotlyjs='cdn', post_script=post_script)
    logging.info(f'Wrote interactive hierarchy view to {output_html}')
    try:
        import webbrowser
        webbrowser.open('file://' + os.path.abspath(output_html))
    except Exception:
        logging.debug('Could not auto-open a browser; open the file above manually.')
    return output_html


def placer_wrapper(verilog, top, vmap, inputs, output, sa, draw, draw_hierarchy=False, solver='cpsat',
                    enable_partitioning=False, seed_cpsat_with_box_packer=False, area_slack=0.0,
                    ilp_objective='perimeter'):
    with open(verilog, 'r') as fp:
        input_data = json.load(fp)
    with open(vmap, 'r') as fp:
        lines = fp.readlines()
        for line in lines:
            line = line.split()
            ln = line[1].replace(".gds", "")
            with open(f'{inputs}/{ln}.json', 'r') as fp1:
                leaf_json = json.load(fp1)
                leaf_data = {'abstract_template_name':line[0], 'concrete_template_name':ln}
                leaf_data['bbox'] = leaf_json['bbox'] if 'bbox' in leaf_json else None
                leaf_data['terminals'] = [t for t in leaf_json['terminals'] if t['netType'] == 'pin'] if 'terminals' in leaf_json else []
                for t in leaf_data['terminals']:
                    if 'netName' in t:
                        t['netName'] = t['netName'].upper()
                leaf_data['constraints'] = []
                if 'leaves' not in input_data:
                    input_data['leaves'] = []
                input_data['leaves'].append(leaf_data)
    
    #with open('placement_input.json', "wt") as fp:
    #    fp.write(json.dumps(input_data, indent=2) + '\n')
    placement_data = pythonic_placer(top, input_data, not sa, solver=solver,
                                      enable_partitioning=enable_partitioning,
                                      seed_cpsat_with_box_packer=seed_cpsat_with_box_packer,
                                      area_slack=area_slack, ilp_objective=ilp_objective)
    logging.info(f'Writing output file : {output}')
    with open(output, "wt") as fp:
        json.dump(placement_data, fp=fp, indent=2)
    check_placement(placement_data)
    for module in placement_data['modules']:
        if top in module["concrete_name"]:
            leaf_area, bbox_area, white_pct = compute_leaf_utilization(placement_data, module['concrete_name'])
            logging.info(f'{module["concrete_name"]}: bbox area={bbox_area:.0f}, leaf cell area={leaf_area:.0f}, '
                         f'white space={white_pct:.2f}%')
    if draw:
        for module in placement_data['modules']:
            if top in module["concrete_name"]:
                draw_placement(placement_data, module["concrete_name"])
    if draw_hierarchy:
        for module in placement_data['modules']:
            if top in module["concrete_name"]:
                draw_placement_hierarchical(placement_data, module["concrete_name"])

def compute_leaf_utilization(placement_data, top_concrete_name):
    leaves = {x['concrete_name']: x for x in placement_data['leaves']}
    modules = {x['concrete_name']: x for x in placement_data['modules']}

    total_leaf_area = 0.0

    def walk(concrete_name, accum_tr):
        nonlocal total_leaf_area
        if concrete_name in leaves:
            bbox = leaves[concrete_name]['bbox']
            rect = accum_tr.hitRect(Rect(*bbox)).canonical()
            total_leaf_area += (rect.urx - rect.llx) * (rect.ury - rect.lly)
            return
        module = modules[concrete_name]
        for instance in module['instances']:
            tr = Transformation(instance['transformation']['oX'], instance['transformation']['oY'],
                                 instance['transformation']['sX'], instance['transformation']['sY'])
            walk(instance['concrete_template_name'], accum_tr.postMult(tr))

    walk(top_concrete_name, Transformation())
    top_bbox = modules[top_concrete_name]['bbox']
    bbox_area = (top_bbox[2] - top_bbox[0]) * (top_bbox[3] - top_bbox[1])
    white_space_pct = (bbox_area - total_leaf_area) / bbox_area * 100 if bbox_area else 0.0
    return total_leaf_area, bbox_area, white_space_pct


def check_placement(placement_data):
    leaves = {x['concrete_name']: x for x in placement_data['leaves']}
    modules = {x['concrete_name']: x for x in placement_data['modules']}
    scale_factor = placement_data['scale_factor']
    for mname, module in modules.items():
        bboxes = [None] * len(module['instances'])
        instance_map = dict()
        for i, instance in enumerate(module['instances']):
            instance_map[instance['instance_name']] = i
            concrete_name = instance['concrete_template_name']
            if concrete_name in leaves:
                bbox = leaves[concrete_name]['bbox']
            elif concrete_name in modules:
                bbox = modules[concrete_name]['bbox']
            else:
                assert False

            bboxes[i] = Transformation( instance['transformation']['oX'], instance['transformation']['oY'],
                instance['transformation']['sX'], instance['transformation']['sY']).hitRect(Rect(*bbox)).canonical()

        if bboxes and 'bbox' in module:
            tight = [min(b.llx for b in bboxes), min(b.lly for b in bboxes),
                     max(b.urx for b in bboxes), max(b.ury for b in bboxes)]
            mllx, mlly, murx, mury = module['bbox']
            assert tight[0] >= mllx and tight[1] >= mlly and tight[2] <= murx and tight[3] <= mury, (
                f"Module {mname!r} declared bbox {module['bbox']} does not contain the composed "
                f"tight bound of its instances {tight}")

        for i in range(len(bboxes)):
            for j in range(i + 1, len(bboxes)):
                assert not bboxes[i].overlaps(bboxes[j]), f'{module["instances"][i]} and {module["instances"][j]} overlap'
        for constraint in module['constraints']:
            if constraint['constraint'] == 'Order':
                instances = constraint['instances']
                for i in range(len(instances) - 1):
                    if constraint['direction'] == 'left_to_right':
                        assert bboxes[instance_map[instances[i]]].urx <= bboxes[instance_map[instances[i + 1]]].llx, f"Ordering violated between {instances[i]} {instances[i + 1]}"
                    elif constraint['direction'] == 'right_to_left':
                        assert bboxes[instance_map[instances[i]]].llx >= bboxes[instance_map[instances[i + 1]]].urx, f"Ordering violated between {instances[i]} {instances[i + 1]}"
                    elif constraint['direction'] == 'bottom_to_top':
                        assert bboxes[instance_map[instances[i]]].ury <= bboxes[instance_map[instances[i + 1]]].lly, f"Ordering violated between {instances[i]} {instances[i + 1]}"
                    elif constraint['direction'] == 'top_to_bottom':
                        assert bboxes[instance_map[instances[i]]].lly >= bboxes[instance_map[instances[i + 1]]].ury, f"Ordering violated between {instances[i]} {instances[i + 1]}"
            elif constraint['constraint'] == 'SymmetricBlocks':
                pairs = constraint['pairs']
                for i in range(len(pairs)):
                    bbox1 = bboxes[instance_map[pairs[i][0]]]
                    bbox2 = bboxes[instance_map[pairs[i][0]]]
                    if len(pairs[i]) == 2:
                        bbox2 = bboxes[instance_map[pairs[i][1]]]
                    if constraint['direction'] == 'V':
                        assert bbox1.lly + bbox1.ury == bbox2.lly + bbox2.ury, f"Center Y's don't match for symm blocks {pairs[i]}"
                    else:
                        assert bbox1.llx + bbox1.urx == bbox2.llx + bbox2.urx, f"Center X's don't match for symm blocks {pairs[i]}"
                bbox1 = bboxes[instance_map[pairs[0][0]]]
                bbox2 = bboxes[instance_map[pairs[0][0]]]
                if len(pairs[0]) == 2:
                    bbox2 = bboxes[instance_map[pairs[0][1]]]
                for pair in pairs[1:]:
                    bbox3 = bboxes[instance_map[pair[0]]]
                    bbox4 = bboxes[instance_map[pair[0]]]
                    if len(pair) == 2:
                        bbox4 = bboxes[instance_map[pair[1]]]
                    if constraint['direction'] == 'V':
                        assert bbox1.llx + bbox1.urx + bbox2.llx + bbox2.urx == bbox3.llx + bbox3.urx + bbox4.llx + bbox4.urx, f"Center X's don't match for symm blocks {pairs[0]} {pair}"
                    else:
                        assert bbox1.lly + bbox1.ury + bbox2.lly + bbox2.ury == bbox3.lly + bbox3.ury + bbox4.lly + bbox4.ury, f"Center Y's don't match for symm blocks {pairs[0]} {pair}"
            elif constraint['constraint'] == "Align":
                instances = constraint['instances']
                line = constraint['line']
                i0 = instances[0]
                for i1 in instances[1:]:
                    if line == 'h_bottom':
                        assert bboxes[instance_map[i0]].lly == bboxes[instance_map[i1]].lly, f'Align h_bottom violation {i0} {i1}'
                    elif line == 'h_top':
                        assert bboxes[instance_map[i0]].ury == bboxes[instance_map[i1]].ury, f'Align h_top violation {i0} {i1}'
                    elif line == 'v_left':
                        assert bboxes[instance_map[i0]].llx == bboxes[instance_map[i1]].llx, f'Align v_left violation {i0} {i1}'
                    elif line == 'v_right':
                        assert bboxes[instance_map[i0]].urx == bboxes[instance_map[i1]].urx, f'Align v_right violation {i0} {i1}'
            elif constraint['constraint'] == "Spread":
                instances = constraint['instances']
                distance = constraint['distance'] * scale_factor
                for i0, i1 in itertools.combinations(instances, 2):
                    bbox0, bbox1 = bboxes[instance_map[i0]], bboxes[instance_map[i1]]
                    if constraint['direction'] == 'horizontal':
                        assert bbox0.urx + distance <= bbox1.llx or bbox1.urx + distance <= bbox0.llx, f'Horizontal spread violation {i0} {i1}'
                    else:
                        assert bbox0.ury + distance <= bbox1.lly or bbox1.ury + distance <= bbox0.lly, f'Vertical spread violation {i0} {i1}'

                    

if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument( "-n", "--netlist", "-v", "--verilog", dest="verilog", metavar="NETLIST_JSON", type=str, default="",
                     help='<filename.netlist.json> (-v/--verilog: the old name)')
    ap.add_argument( "-t", "--top", type=str, default="", help='<top module name>')
    ap.add_argument( "-m", "--map", type=str, default="", help='<map file in the 3_pnr/inputs directory>')
    ap.add_argument( "-i", "--inputs", type=str, default="3_pnr/inputs", help='<path of 3_pnr/inputs directory>')
    ap.add_argument( "-o", "--output", type=str, default="placement_output.json", help='<output placement file>')
    ap.add_argument( "-s", "--sa", action='store_true', help='<use simulated annealing placer>')
    ap.add_argument( "--solver", type=str, choices=['mip', 'cpsat'], default='cpsat',
        help='<exact solver backend for place_using_ilp/place_using_cpsat: '
             '"mip" (default, Gurobi via python-mip, minimizes W+H perimeter proxy) or '
             '"cpsat" (OR-Tools CP-SAT, native AddNoOverlap2D packing + true W*H area objective)>')
    ap.add_argument( "-d", "--draw", action='store_true', help='<draw layout on browser canvas>')
    ap.add_argument( "-H", "--draw-hierarchy", action='store_true',
        help='<write an interactive HTML view for navigating hierarchy levels: click a box to '
             'select it, "+" to descend into it (if it is a placed module), "-" to go back up>')
    ap.add_argument( "--enable-partitioning", action='store_true',
        help='<off by default -- route modules that hierarchy_partition.is_likely_hard() flags '
             'through KaHyPar hypergraph-partitioned placement instead of solving them directly. ')
    ap.add_argument( "--seed-cpsat-with-box-packer", action='store_true',
        help='<off by default -- for modules over 10 instances routed through place_using_cpsat, '
             'seed its search with a box_packer.py simulated-annealing packing via AddHint, '
             'instead of letting CP-SAT start cold. Only takes effect with --solver cpsat.')
    ap.add_argument( "--area-slack", type=float, default=0.0,
        help='<default 0.0 (off) -- CP-SAT only. Fraction of the area-optimal pass\'s best_area '
             'the HPWL pass is allowed to give back (area <= best_area*(1+slack)) in exchange for '
             'shorter/fewer-hop wires. Area-optimal packing can starve electrically-critical nets '
             'of routing room; a small slack (e.g. 0.1-0.2) trades some density back for signal '
             'integrity on those nets.>')
    ap.add_argument( "--ilp-objective", type=str, choices=['perimeter', 'area'], default='perimeter',
        help='<ILP placer objective: "perimeter" (default, W+H -- python-mip models only linear '
             'objectives) or "area" (true W*H, solved by gurobipy as a non-convex QP)>')
    ap.add_argument( "-l", "--loglevel", type=str, choices=['DEBUG','INFO','WARNING','ERROR','CRITICAL'], default="INFO", help="logging level (default: %(default)s)")
    args = ap.parse_args()
    print(logging.getLevelName(args.loglevel), args.loglevel)
    logging.basicConfig(format="{asctime}-{levelname} {message}", style="{", datefmt="%Y-%m-%d,%H:%M:%S", level=logging.getLevelName(args.loglevel))
    logging.info(f"verilog file : {args.verilog}")
    logging.info(f"map file     : {args.map}")
    logging.info(f"top module   : {args.top}")
    logging.info(f"input dir    : {args.inputs}")
    logging.info(f"output       : {args.output}")
    if args.verilog == "" or args.inputs == "" or args.map == "" or args.top == "":
        ap.print_help()
        exit()
    placer_wrapper(args.verilog, args.top, args.map, args.inputs, args.output, args.sa, args.draw, args.draw_hierarchy, args.solver,
                    enable_partitioning=args.enable_partitioning,
                    seed_cpsat_with_box_packer=args.seed_cpsat_with_box_packer,
                    area_slack=args.area_slack, ilp_objective=args.ilp_objective)
