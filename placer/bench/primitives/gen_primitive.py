import json
import pathlib
import yaml
from bench.pdk.klrun import run_klayout

_HERE = pathlib.Path(__file__).resolve().parent
_GEN_SCRIPT = _HERE / "_klayout_gen.py"


def load_manifest(path=None):
    path = path or _HERE / "manifest.yaml"
    raw = yaml.safe_load(pathlib.Path(path).read_text())
    out = []
    for d in raw.get("devices", []):
        out.append({"abstract": d["abstract"], "pcell": d["pcell"],
                    "params": d["params"], "pins": d["pins"],
                    "kind": d.get("kind", "fet"),
                    "diode": d.get("diode", False),
                    "variants": [tuple(v) for v in d.get("variants", [[1, 1]])],
                    "group": None})
    for g in raw.get("groups", []):
        out.append({**g, "group": g, "variants": [tuple(v) for v in g.get("variants", [[1, 1]])]})
    return out


def concrete_name(abstract, nf, m):
    return f"{abstract}_X{nf}_Y{m}"


def draw(entry, variant, out_dir):
    """generate()'s KLayout run alone (klrun.draw_cells runs these side by
    side); bridge() completes a diode's cell."""
    nf, m = variant
    out = pathlib.Path(out_dir) / f"{concrete_name(entry['abstract'], nf, m)}.gds"
    proc = run_klayout(str(_GEN_SCRIPT),
                       [entry["pcell"], json.dumps(entry["params"]),
                        str(nf), str(m), str(out), entry.get("kind", "fet")])
    if proc.returncode != 0:
        raise RuntimeError(f"klayout failed for {entry['abstract']}:\n{proc.stderr}")
    return out


def bridge(entry, out):
    """A diode-connected FET's drain-gate bridge, into its drawn GDS."""
    if entry.get("diode"):
        from bench.primitives._diode_short import add_bridge
        add_bridge(out)


def generate(entry, variant, out_dir):
    out = draw(entry, variant, out_dir)
    bridge(entry, out)
    return out


def main():
    lib = _HERE / "lib"
    lib.mkdir(exist_ok=True)
    lines = []
    for e in load_manifest():
        if e["group"]:
            continue                       # groups handled by gen_group.main()
        for v in e["variants"]:
            gds = generate(e, v, lib)
            lines.append(f"{e['abstract']} {gds.name}")
    (lib / "primitives.map").write_text("\n".join(lines) + "\n")
    print(f"generated {len(lines)} primitive GDS into {lib}")


if __name__ == "__main__":
    main()
