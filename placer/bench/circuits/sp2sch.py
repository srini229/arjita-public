#!/usr/bin/env python3
"""A hierarchical SPICE netlist -> xschem schematics + symbols, bottom-up.

    python3 -m bench.circuits.sp2sch <netlist.sp> <outdir> [--top NAME] [--align-widths]
        [--props props.json] [--rcfile xschemrc]

Every .subckt becomes <outdir>/<name>.sch and, through xschem's own
make_sym.awk, <name>.sym, children before parents:
  - sky130 nfet/pfet M- or X-cards become the PDK's sky130_fd_pr/*.sym (W in
    um, total over the fingers, sky130's convention); `--align-widths` reads
    `w` as ALIGN does, per finger, so W = w * nf;
  - an X-card of another subckt becomes an instance of that subckt's symbol;
  - every net is a lab_pin at the pin coordinate xschem reports, so the
    connectivity is the netlist's by construction;
  - ports: supplies (VDD*/VSS*/GND*) iopin -- the placer flow reads
    bidirectional ports as power/ground -- names starting OUT, and the
    subckt's driven outputs listed in --outputs, opin; the rest ipin.
`--props` adds instance properties: {"subckt": {"M1": "symm=V1:out", ...}}.
xschem runs headless (--no_x) with the PDK's xschemrc, not the user's (its
save hook would start a placement).
"""
import argparse
import json
import math
import os
import pathlib
import re
import subprocess
import sys

PDK_XSCHEMRC = "/tools/open_pdks/sky130/sky130B/libs.tech/xschem/xschemrc"
MAKE_SYM = "/usr/local/share/xschem/make_sym.awk"
SUPPLY_RE = re.compile(r"^(vdd|vss|gnd|vcc|avdd|avss|dvdd|dvss)\w*$", re.IGNORECASE)
FET = {"nfet_01v8": "sky130_fd_pr/nfet_01v8.sym", "pfet_01v8": "sky130_fd_pr/pfet_01v8.sym",
       "nfet_01v8_lvt": "sky130_fd_pr/nfet_01v8_lvt.sym", "pfet_01v8_lvt": "sky130_fd_pr/pfet_01v8_lvt.sym"}
_SI = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "meg": 1e6, "g": 1e9}


def _num(v):
    v = v.strip().lower()
    m = re.match(r"^([-+0-9.e]+)(meg|[fpnumkg])?$", v)
    if not m:
        raise ValueError(f"not a number: {v!r}")
    return float(m.group(1)) * _SI.get(m.group(2) or "", 1.0)


def parse(path):
    """{name: {"ports": [...], "insts": [{"name", "nodes", "ref", "params"}]}}, in file order."""
    return parse_text(pathlib.Path(path).read_text())


def parse_text(text):
    """parse(), on the netlist's text."""
    lines, cur = [], None
    for raw in text.splitlines():
        if raw.startswith("+") and lines:
            lines[-1] += " " + raw[1:]
        else:
            lines.append(raw)
    subckts = {}
    for line in lines:
        t = line.split()
        if not t or t[0].startswith("*"):
            continue
        if t[0].lower() == ".subckt":
            cur = subckts.setdefault(t[1], {"ports": t[2:], "insts": []})
        elif t[0].lower() == ".ends":
            cur = None
        elif cur is not None and t[0][0].upper() in "MX":
            params = {k.lower(): v for k, v in (p.split("=", 1) for p in t if "=" in p)}
            words = [w for w in t[1:] if "=" not in w]
            cur["insts"].append({"name": t[0], "nodes": words[:-1], "ref": words[-1], "params": params})
    return subckts


def _fet_kind(ref):
    m = re.search(r"sky130_fd_pr__(\w+)$", ref)
    return m.group(1) if m and m.group(1) in FET else None


def _order(subckts, top):
    """Children before parents, from `top` down."""
    out, seen = [], set()

    def visit(n):
        if n in seen or n not in subckts:
            return
        seen.add(n)
        for i in subckts[n]["insts"]:
            visit(i["ref"])
        out.append(n)
    visit(top)
    return out


def _fet_props(inst, align_widths):
    p = inst["params"]
    nf = int(float(p.get("nf", 1)))
    w = _num(p["w"]) * 1e6
    l = _num(p["l"]) * 1e6
    W = w * nf if align_widths else w
    m = int(float(p.get("m", p.get("mult", 1))))
    name = inst["name"][1:] if inst["name"][0] in "Xx" else inst["name"]
    return name, {"W": f"{W:g}", "L": f"{l:g}", "nf": str(nf), "mult": str(m),
                  "model": _fet_kind(inst["ref"]), "spiceprefix": "X"}


def _tcl_props(d):
    return " ".join(f"{k}={v}" for k, v in d.items())


def subckt_tcl(name, sc, subckts, outdir, align_widths, props, outputs):
    """xschem Tcl that draws subckt `name` and saves <outdir>/<name>.sch."""
    insts = sc["insts"]
    n = len(insts)
    cols = max(1, math.ceil(math.sqrt(n)))
    big = any(i["ref"] in subckts for i in insts)
    dx, dy = (520, 0) if big else (260, 220)
    if big:      # subckt symbols: their height grows with their pin count
        dy = max(260, 20 * max(len(subckts[i["ref"]]["ports"]) for i in insts if i["ref"] in subckts) + 140)
    tcl = ["xschem clear force"]
    pins = []                                                  # (inst name, pin, net)
    extra = props.get(name, {})
    for k, inst in enumerate(insts):
        x, y = (k % cols) * dx, (k // cols) * dy
        kind = _fet_kind(inst["ref"])
        if kind:
            iname, p = _fet_props(inst, align_widths)
            if iname in extra:
                p.update(dict(kv.split("=", 1) for kv in extra[iname].split()))
            tcl.append(f"xschem instance {FET[kind]} {x} {y} 0 0 {{name={iname} {_tcl_props(p)}}}")
            pins += [(iname, pin, net) for pin, net in zip(("D", "G", "S", "B"), inst["nodes"])]
        elif inst["ref"] in subckts:
            iname = inst["name"]
            p = {"name": iname}
            if iname in extra:
                p.update(dict(kv.split("=", 1) for kv in extra[iname].split()))
            tcl.append(f"xschem instance {inst['ref']}.sym {x} {y} 0 0 {{{_tcl_props(p)}}}")
            pins += [(iname, pin, net) for pin, net in zip(subckts[inst["ref"]]["ports"], inst["nodes"])]
        else:
            raise ValueError(f"{name}: {inst['name']}: unknown device/subckt {inst['ref']!r}")
    for k, (iname, pin, net) in enumerate(pins):
        tcl.append(f"set c [xschem instance_pin_coord {iname} name {pin}]")
        tcl.append(f"xschem instance lab_pin.sym [lindex $c 1] [lindex $c 2] 0 "
                   f"[expr {{[lindex $c 1] > [lindex [xschem instance_pos {iname}] 1] ? 1 : 0}}] "
                   f"{{name=l{k} sig_type=std_logic lab={net}}}")
    for k, port in enumerate(sc["ports"]):
        sym = ("iopin.sym" if SUPPLY_RE.match(port)
               else "opin.sym" if port.upper().startswith("OUT") or port in outputs.get(name, ()) else "ipin.sym")
        tcl.append(f"xschem instance {sym} -240 {k * 30} 0 0 {{name=p{k} lab={port}}}")
    tcl.append(f"xschem saveas {outdir / (name + '.sch')}")
    return tcl


def generate(netlist, outdir, top=None, align_widths=False, props=None, outputs=None, rcfile=PDK_XSCHEMRC):
    subckts = parse(netlist)
    top = top or list(subckts)[-1]
    outdir = pathlib.Path(outdir).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    order = _order(subckts, top)
    for name in order:
        tcl = [f"append XSCHEM_LIBRARY_PATH :{outdir}"]
        tcl += subckt_tcl(name, subckts[name], subckts, outdir, align_widths, props or {}, outputs or {})
        tcl.append("xschem exit closewindow force")
        script = outdir / f".{name}.tcl"
        script.write_text("\n".join(tcl) + "\n")
        env = {k: v for k, v in os.environ.items() if k != "DISPLAY"}
        r = subprocess.run(["xschem", "--no_x", "--rcfile", rcfile, "--script", str(script)],
                           cwd=outdir, env=env, capture_output=True, text=True, timeout=600)
        sch = outdir / f"{name}.sch"
        if r.returncode != 0 or not sch.exists():
            raise RuntimeError(f"xschem failed on {name}:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
        subprocess.run(["awk", "-f", MAKE_SYM, "150", str(sch)], cwd=outdir, capture_output=True, check=True)
        script.unlink()
    return order


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("netlist")
    ap.add_argument("outdir")
    ap.add_argument("--top")
    ap.add_argument("--align-widths", action="store_true", help="w is per finger (ALIGN): W = w * nf")
    ap.add_argument("--props", help='JSON {"subckt": {"inst": "key=value ..."}}')
    ap.add_argument("--outputs", help='JSON {"subckt": ["port", ...]}: more output ports (opin)')
    ap.add_argument("--rcfile", default=PDK_XSCHEMRC)
    a = ap.parse_args(argv)
    props = json.loads(pathlib.Path(a.props).read_text()) if a.props else {}
    outputs = json.loads(pathlib.Path(a.outputs).read_text()) if a.outputs else {}
    order = generate(a.netlist, a.outdir, a.top, a.align_widths, props, outputs, a.rcfile)
    print("wrote", ", ".join(f"{n}.sch/.sym" for n in order))
    return 0


if __name__ == "__main__":
    sys.exit(main())
