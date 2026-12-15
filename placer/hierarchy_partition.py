import logging


_HARD_INSTANCE_THRESHOLD = 15


def is_likely_hard(module):
    return len(module['instances']) > _HARD_INSTANCE_THRESHOLD


class AtomicGroup:
    def __init__(self, group_id, instance_names):
        self.id = group_id
        self.instance_names = list(instance_names)
        self.weight = len(self.instance_names)

    def __repr__(self):
        return f'AtomicGroup(id={self.id}, instances={self.instance_names}, weight={self.weight})'


def group_atomic(module, instance_map):
    parent = {name: name for name in instance_map}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[rx] = ry

    for c in module.get('constraints', []):
        if c['constraint'] == 'SymmetricBlocks':
            anchor = None
            for pair in c['pairs']:
                for name in pair:
                    if anchor is None:
                        anchor = name
                    else:
                        union(anchor, name)
        elif c['constraint'] in ('Order', 'Spread', 'Align'):
            names = c['instances']
            for name in names[1:]:
                union(names[0], name)

    by_root = {}
    for name in instance_map:
        by_root.setdefault(find(name), []).append(name)

    return [AtomicGroup(i, names) for i, names in enumerate(by_root.values())]


def build_hypergraph(groups, nets):
    instance_to_group = {}
    for g in groups:
        for name in g.instance_names:
            instance_to_group[name] = g.id

    hyperedges = []
    for pins in nets.values():
        touched = {instance_to_group[inst] for inst, _formal in pins
                   if inst in instance_to_group}
        if len(touched) >= 2:
            hyperedges.append(sorted(touched))
    return hyperedges


class LeafCluster:
    def __init__(self, groups):
        self.groups = groups

    def __repr__(self):
        n = sum(g.weight for g in self.groups)
        return f'LeafCluster({n} instances across {len(self.groups)} group(s))'


class InternalCluster:
    def __init__(self, left, right):
        self.left = left
        self.right = right

    def __repr__(self):
        return f'InternalCluster(left={self.left!r}, right={self.right!r})'


_KAHYPAR_INI_NAME = 'cut_kKaHyPar_sea20.ini'


def _kahypar_ini_path():
    # KaHyPar's preset is not bundled (KaHyPar is GPL-3.0). Point KAHYPAR_INI at
    # config/cut_kKaHyPar_sea20.ini from the KaHyPar sources, or place that file
    # in placer/scripts/.
    import os
    path = os.environ.get('KAHYPAR_INI') or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'scripts', _KAHYPAR_INI_NAME)
    if not os.path.isfile(path):
        raise RuntimeError(
            f'KaHyPar preset not found at {path}: set KAHYPAR_INI to the path of '
            f"KaHyPar's config/{_KAHYPAR_INI_NAME}")
    return path


def kahypar_bisect(groups, hyperedges):
    try:
        import kahypar
    except ImportError as e:
        raise RuntimeError(f'kahypar is not installed: {e}') from e
    ini_path = _kahypar_ini_path()

    id_list = [g.id for g in groups]
    id_to_index = {gid: i for i, gid in enumerate(id_list)}
    node_weights = [g.weight for g in groups]

    flat_edges = []
    edge_indices = [0]
    for edge in hyperedges:
        flat_edges.extend(id_to_index[gid] for gid in edge)
        edge_indices.append(len(flat_edges))

    try:
        hypergraph = kahypar.Hypergraph(
            len(groups), len(hyperedges), edge_indices, flat_edges, 2,
            [], node_weights)
        context = kahypar.Context()
        context.loadINIconfiguration(ini_path)
        context.setK(2)
        context.setEpsilon(0.1)
        context.suppressOutput(True)
        kahypar.partition(hypergraph, context)
        block_ids = [hypergraph.blockID(i) for i in range(len(groups))]
    except Exception as e:
        raise RuntimeError(f'KaHyPar partition call failed: {e}') from e

    left = {id_list[i] for i, b in enumerate(block_ids) if b == 0}
    right = {id_list[i] for i, b in enumerate(block_ids) if b == 1}
    if not left or not right:
        raise RuntimeError(f'KaHyPar returned a degenerate split: left={left}, right={right}')
    return left, right


def build_partition_tree(groups, hyperedges, target_size=_HARD_INSTANCE_THRESHOLD,
                          bisect_fn=kahypar_bisect):
    total_weight = sum(g.weight for g in groups)
    if total_weight <= target_size or len(groups) <= 1:
        return LeafCluster(groups)

    left_ids, right_ids = bisect_fn(groups, hyperedges)
    left_groups = [g for g in groups if g.id in left_ids]
    right_groups = [g for g in groups if g.id in right_ids]
    left_edges = [e for e in hyperedges if all(gid in left_ids for gid in e)]
    right_edges = [e for e in hyperedges if all(gid in right_ids for gid in e)]

    left = build_partition_tree(left_groups, left_edges, target_size, bisect_fn)
    right = build_partition_tree(right_groups, right_edges, target_size, bisect_fn)
    return InternalCluster(left, right)


def _project_constraints(constraints, cluster_instance_names):
    cluster_instance_names = set(cluster_instance_names)
    projected = []
    for c in constraints:
        if c['constraint'] == 'SymmetricBlocks':
            referenced = {name for pair in c['pairs'] for name in pair}
        elif c['constraint'] in ('Order', 'Spread', 'Align'):
            referenced = set(c['instances'])
        else:
            continue
        if referenced <= cluster_instance_names:
            projected.append(c)
        elif referenced & cluster_instance_names:
            raise RuntimeError(
                f'Constraint {c} references instances split across partition '
                f'clusters; group_atomic should have prevented this')
    return projected


def _leaf_cluster_module(cluster, path, original_module):
    cluster_names = {name for g in cluster.groups for name in g.instance_names}
    selected = [dict(i) for i in original_module['instances']
                if i['instance_name'] in cluster_names]
    if len(selected) != len(cluster_names):
        missing = cluster_names - {i['instance_name'] for i in selected}
        raise RuntimeError(f'cluster references instance(s) not found in '
                            f'{original_module["name"]!r}: {missing}')
    return {
        'name': f'{original_module["name"]}__cluster_{path}',
        'instances': selected,
        'constraints': _project_constraints(original_module.get('constraints', []), cluster_names),
        'global_signals': set(original_module.get('global_signals', set())),
    }


def _internal_cluster_module(path, left_abstract_name, right_abstract_name, cut_nets,
                              original_module):
    def fa_map_for(child_abstract_name):
        return [{'formal': net, 'actual': net} for net in cut_nets]

    return {
        'name': f'{original_module["name"]}__cluster_{path}',
        'instances': [
            {'instance_name': f'left_{path}', 'abstract_template_name': left_abstract_name,
             'fa_map': fa_map_for(left_abstract_name)},
            {'instance_name': f'right_{path}', 'abstract_template_name': right_abstract_name,
             'fa_map': fa_map_for(right_abstract_name)},
        ],
        'constraints': [],
        'global_signals': set(original_module.get('global_signals', set())),
    }


def _cut_nets_between(left_groups, right_groups, nets):
    left_names = {name for g in left_groups for name in g.instance_names}
    right_names = {name for g in right_groups for name in g.instance_names}
    cut = set()
    for net_name, pins in nets.items():
        touched_names = {inst for inst, _formal in pins}
        if touched_names & left_names and touched_names & right_names:
            cut.add(net_name)
    return sorted(cut)


def _place_and_get_solution(synthetic_module, placement_data, place_fn):
    before = len(placement_data.get('modules', []))
    place_fn(placement_data, synthetic_module, False, 'cpsat')
    produced = [m for m in placement_data['modules'][before:]
                if m['abstract_name'] == synthetic_module['name']]
    if not produced:
        raise RuntimeError(f'place_fn produced no concrete variant for {synthetic_module["name"]}')
    best = produced[0]
    llx, lly, urx, ury = best['bbox']
    return {
        'width': urx - llx, 'height': ury - lly, 'area': (urx - llx) * (ury - lly),
        'abstract_name': best['abstract_name'], 'concrete_name': best['concrete_name'],
    }


def _place_tree(cluster, path, original_module, nets, placement_data, place_fn):
    if isinstance(cluster, LeafCluster):
        synthetic = _leaf_cluster_module(cluster, path, original_module)
        sol = _place_and_get_solution(synthetic, placement_data, place_fn)
        return sol['abstract_name']

    left_abstract = _place_tree(cluster.left, f'{path}_0', original_module, nets, placement_data, place_fn)
    right_abstract = _place_tree(cluster.right, f'{path}_1', original_module, nets, placement_data, place_fn)
    left_groups = cluster.left.groups if isinstance(cluster.left, LeafCluster) else _all_groups(cluster.left)
    right_groups = cluster.right.groups if isinstance(cluster.right, LeafCluster) else _all_groups(cluster.right)
    cut_nets = _cut_nets_between(left_groups, right_groups, nets)
    synthetic = _internal_cluster_module(path, left_abstract, right_abstract, cut_nets, original_module)
    sol = _place_and_get_solution(synthetic, placement_data, place_fn)
    return sol['abstract_name']


def _all_groups(cluster):
    if isinstance(cluster, LeafCluster):
        return cluster.groups
    return _all_groups(cluster.left) + _all_groups(cluster.right)


def _compose_original_instance_data(root_concrete_name, original_instance_names,
                                     instance_sizes_all, placement_data, transformation_cls,
                                     module_name='<unknown>'):
    modules_by_concrete = {m['concrete_name']: m for m in placement_data['modules']}
    leaves_by_concrete = {leaf['concrete_name']: leaf for leaf in placement_data['leaves']}
    templates_by_concrete = {**leaves_by_concrete, **modules_by_concrete}

    transformations = {}
    concrete_template_by_instance = {}

    def walk(concrete_name, accum_tr):
        module = modules_by_concrete[concrete_name]
        for instance in module['instances']:
            tr = transformation_cls(instance['transformation']['oX'], instance['transformation']['oY'],
                                     instance['transformation']['sX'], instance['transformation']['sY'])
            child_accum = accum_tr.postMult(tr)
            name = instance['instance_name']
            if name in original_instance_names:
                transformations[name] = {'oX': child_accum.oX, 'oY': child_accum.oY,
                                          'sX': child_accum.sX, 'sY': child_accum.sY}
                concrete_template_by_instance[name] = instance['concrete_template_name']
            else:
                walk(instance['concrete_template_name'], child_accum)

    walk(root_concrete_name, transformation_cls())

    block_variant_by_name = {}
    for name, concrete_name in concrete_template_by_instance.items():
        template = templates_by_concrete.get(concrete_name)
        variant_index = 0
        if template is not None:
            llx, lly, urx, ury = template['bbox']
            w, h = urx - llx, ury - lly
            matches = [i for i, variant in enumerate(instance_sizes_all.get(name, []))
                       if variant[0] == w and variant[1] == h]
            if matches:
                variant_index = matches[0]
            if len(matches) > 1:
                logging.warning(
                    f'Ambiguous block_variant match for instance {name!r} in module '
                    f'{module_name!r}: variants at indices {matches} all have footprint '
                    f'({w}, {h}); resolving to first match (index {matches[0]}) -- if these '
                    f'variants differ in pin layout, this may pick the wrong one')
        block_variant_by_name[name] = variant_index

    return transformations, block_variant_by_name


def place_via_partition_tree(constraints, instance_map, module, nets, instance_sizes_all,
                              instance_pins_all, scale_factor, placement_data, place_fn,
                              transformation_cls, target_size=_HARD_INSTANCE_THRESHOLD,
                              bisect_fn=kahypar_bisect):
    snapshot = list(placement_data.get('modules', []))
    try:
        if any(c['constraint'] == 'Boundary' for c in constraints):
            logging.warning(f'{module["name"]!r}: module has a Boundary constraint, which the '
                             f'partitioned path does not enforce; skipping partitioned placement')
            placement_data['modules'] = snapshot
            return False
        groups = group_atomic(module, instance_map)
        hyperedges = build_hypergraph(groups, nets)
        tree = build_partition_tree(groups, hyperedges, target_size, bisect_fn)
        if isinstance(tree, LeafCluster):
            logging.info(f'{module["name"]!r}: partition tree is a single leaf '
                         f'({sum(g.weight for g in groups)} instance(s) across '
                         f'{len(groups)} atomic group(s)) -- nothing for KaHyPar to '
                         f'usefully split; skipping partitioned placement')
            placement_data['modules'] = snapshot
            return False
        root_abstract = _place_tree(tree, 'root', module, nets, placement_data, place_fn)

        root_modules = [m for m in placement_data['modules'] if m['abstract_name'] == root_abstract]
        if not root_modules:
            raise RuntimeError(f'partitioned placement produced no root module for {root_abstract!r}')
        root = root_modules[0]
        llx, lly, urx, ury = root['bbox']
        width, height = urx - llx, ury - lly

        original_instance_names = {inst['instance_name'] for inst in module['instances']}
        transformations, block_variant_by_name = _compose_original_instance_data(
            root['concrete_name'], original_instance_names, instance_sizes_all, placement_data,
            transformation_cls, module_name=module['name'])
        if set(transformations) != original_instance_names:
            missing = original_instance_names - set(transformations)
            raise RuntimeError(f'composed transformations missing instances: {missing}')

        block_variant = [0] * len(instance_map)
        for name, idx in instance_map.items():
            block_variant[idx] = block_variant_by_name.get(name, 0)
    except (Exception, SystemExit) as e:
        logging.warning(f'Partitioned placement failed for {module["name"]!r}: {e!r}; '
                         f'falling back to direct solve')
        placement_data['modules'] = snapshot
        return False

    return {
        'cost': width * height,
        'width': width,
        'height': height,
        'area': width * height,
        'hpwl': 0.0,
        'transformations': transformations,
        'block_variant': block_variant,
    }
