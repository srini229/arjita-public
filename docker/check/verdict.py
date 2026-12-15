#!/usr/bin/env python3
"""verdict.py <demo folder> <out dir> <seconds>   one line for a circuit; exit 1 unless all held
verdict.py --menus <shared dir>                  the two Arjita menus, as every run saw them

Reads what xschem_check.tcl and klayout_check.py wrote (xschem.json, klayout.json) and the
log of the KLayout that Place & Legalize opened (arjita_work/klayout_launch.log: the routing
macros print every dialog's text there, `route: ...`, `pwr-grid: ...`, `lvs: ...`), and the
LVS database flow.sh had the course's converter write (lvs_browser.lvsdb)."""
import json
import os
import re
import sys

XSCHEM_MENU = ["Place & Legalize...", "Set symmetry", "Toggle power-grid", "Detect primitives",
               "Interleave selection as group...", "Save schematic as topology...",
               "Export design (.arjita)...", "Import design (.arjita)..."]
KLAYOUT_MENU = ["Generate Power Grid", "Create Corridor", "Route Net", "Route All Nets", "Route Hierarchy",
                "Nets Panel", "Link to Schematic...", "Open Schematic", "Export design (.arjita)"]
SKY130 = ["Route as Bus...", "Run Magic LVS (placement)"]
SHORTCUTS = {"Create Corridor": "Ctrl+Shift+C", "Route Net": "Ctrl+Shift+M", "Nets Panel": "Ctrl+Shift+N"}
# what the READMEs say Detect primitives reports, and Save schematic as topology answers
DETECT = {"2_strongarm_latch": ["INVERTER1", "INVERTER2"], "4_ldo": ["OTA1", "symmetric about V1"]}
SAVED = {"1_inverter": "saved INVERTER (2 devices)", "3_ota": "saved OTA (5 devices)"}
GRID = {"2_strongarm_latch", "3_ota", "4_ldo"}
MATCH = "Circuits match uniquely."


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError) as exc:
        return {"error": f"{os.path.basename(path)}: {exc}"}


def lvs_browser(path):
    """What KLayout's LVS browser shows for the top circuit of the database flow.sh had the
    course's converter write: "match", "nomatch", ... (the word after the two circuit names in
    the cross-reference), or why there is none."""
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        log = os.path.join(os.path.dirname(path), "lvs_browser.log")
        said = open(log, errors="replace").read().strip().splitlines() if os.path.isfile(log) else []
        return "nothing: the converter wrote no database" + (f" ({said[-1][:200]})" if said else "")
    found = re.search(r"^xref\(\s*^\s*circuit\((\S+) (\S+) (\w+)", text, re.M)
    return found.group(3) if found else "no cross-reference"


def circuit(folder, out, seconds):
    xs, kl = load(os.path.join(out, "xschem.json")), load(os.path.join(out, "klayout.json"))
    demo = os.path.join(os.path.dirname(out), "demo", folder)
    log_path = os.path.join(demo, "arjita_work", "klayout_launch.log")
    log = open(log_path, errors="replace").read() if os.path.isfile(log_path) else ""
    bad, good = [], []
    for name, r in (("xschem", xs), ("KLayout", kl)):
        if r.get("error"):
            bad.append(f"{name}: {r['error'].strip().splitlines()[-1]}")
    if xs.get("place", "").startswith("sfp: placed"):
        good.append("placed")
    else:
        bad.append("not placed: " + (xs.get("place") or "no answer")[:200])
    for want in DETECT.get(folder, []):
        if want not in xs.get("detect", ""):
            bad.append(f"Detect primitives did not report {want}")
    if folder in DETECT and not any(b.startswith("Detect") for b in bad):
        good.append("primitives detected")
    steps = kl.get("steps", [])
    texts = [t for m in kl.get("modals", []) for t in m.get("labels", [])] + log.splitlines()
    if folder in GRID:
        if "grid" in steps and any(l.startswith("pwr-grid: ") for l in log.splitlines()):
            good.append("power grid")
        else:
            bad.append("no power grid")
    if "route" in steps and any(l.startswith("route: ") for l in log.splitlines()):
        good.append("routed")
    else:
        bad.append("not routed")
    debug = [l for l in kl.get("layers", []) if l in ("999/0", "998/0") or l.endswith("/98")]
    if debug:
        bad.append(f"debug layers in the routed layout: {debug}")
    if any(MATCH in t for t in texts) and not any("LVS FAILED" in t for t in texts):
        good.append("LVS: " + MATCH)
    else:
        why = next((t for t in texts if "LVS FAILED" in t), "no LVS verdict")
        bad.append(why[:300])
    browser = lvs_browser(os.path.join(out, "lvs_browser.lvsdb"))
    if browser == "match":
        good.append("LVS browser: match")
    else:
        bad.append(f"the LVS browser (Sky130 > Run Magic LVS) shows {browser}")
    if folder in SAVED:
        if SAVED[folder] in xs.get("save", "") and os.path.isfile(os.path.join(demo, "topologies.yaml")):
            good.append("topology saved")
        else:
            bad.append("topology not saved: " + (xs.get("save") or "no answer")[:200])
    print(f"{folder}: {'; '.join(good)}" + (f" -- FAILED: {'; '.join(bad)}" if bad else "") + f" ({seconds} s)")
    return not bad


def menus(root):
    bad = []
    runs = sorted(d for d in os.listdir(root) if os.path.isfile(os.path.join(root, d, "xschem.json")))
    for d in runs:
        xs, kl = load(os.path.join(root, d, "xschem.json")), load(os.path.join(root, d, "klayout.json"))
        if xs.get("menu") != XSCHEM_MENU:
            bad.append(f"{d}: xschem's Arjita menu is {xs.get('menu')}")
        arjita = kl.get("menus", {}).get("Arjita", [])
        if [e["title"] for e in arjita] != KLAYOUT_MENU:
            bad.append(f"{d}: KLayout's Arjita menu is {[e['title'] for e in arjita]}")
        for e in arjita:
            if e["title"] in SHORTCUTS and e["shortcut"] != SHORTCUTS[e["title"]]:
                bad.append(f"{d}: {e['title']} has the shortcut {e['shortcut']!r}")
        sky = [e["title"] for e in kl.get("menus", {}).get("Sky130", [])]
        if [t for t in SKY130 if t not in sky] :
            bad.append(f"{d}: KLayout's Sky130 menu is {sky}")
    if not runs:
        bad.append("no run")
    print("menus: " + ("; ".join(bad) if bad else
                       f"xschem Arjita ({len(XSCHEM_MENU)} entries), KLayout Arjita ({len(KLAYOUT_MENU)}, in order) "
                       f"and Sky130 ({', '.join(SKY130)}) in all {len(runs)} runs"))
    return not bad


if __name__ == "__main__":
    ok = menus(sys.argv[2]) if sys.argv[1] == "--menus" else circuit(sys.argv[1], sys.argv[2], sys.argv[3])
    sys.exit(0 if ok else 1)
