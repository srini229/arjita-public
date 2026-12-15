"""A SPICE netlist in the form suggest() reads (circuit_classes._read_netlist): every card inside a
.subckt an X card of a sky130 device or of a sub-circuit of the netlist.  Netlists from xschem
(an ideal capacitor is `C1 OUT VSS 1p m=1`), magic and other tools also carry ideal R/C/L cards,
.param expressions, sub-circuit default parameters, sub-circuit names in another case and
`+` continuations; prepare() rewrites those.  The placer's own parser (sp2placement) is not
changed: this is only the class guess's reading.
"""
import ast
import operator
import re

from bench.circuits.sp2placement import IND_MODEL_RE

_KV = re.compile(r"(\w+)\s*=\s*('[^']*'|\{[^}]*\}|\"[^\"]*\"|[^\s=]+)")
_SUFFIX = {"t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "mil": 25.4e-6, "m": 1e-3, "u": 1e-6,
           "n": 1e-9, "p": 1e-12, "f": 1e-15}
_NUMBER = re.compile(r"(?<![\w.])((?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)(meg|mil|[tgkmunpf])?[a-z]*",
                     re.I)
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg,
        ast.UAdd: operator.pos}
STAND_IN = {"R": "sky130_fd_pr__res_generic_po", "C": "sky130_fd_pr__cap_mim_m3_1",
            "L": "sky130_fd_pr__ind_ideal"}     # an ideal R/C/L card, as a device the rules read


def _eval(expr, env):
    """The value of a SPICE expression ({...} or '...' or bare): numbers with SI suffixes,
    + - * / **, parentheses and the parameters in `env` (lower-case names)."""
    text = _NUMBER.sub(lambda m: repr(float(m.group(1)) * _SUFFIX.get((m.group(2) or "").lower(), 1)),
                       expr.strip().strip("{}'\""))

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.Name) and n.id.lower() in env:
            return env[n.id.lower()]
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        raise ValueError(f"cannot evaluate {expr!r}")
    try:
        return float(ev(ast.parse(text, mode="eval")))
    except SyntaxError:
        raise ValueError(f"cannot evaluate {expr!r}") from None


def _params(pairs, env):
    """{name: value} of .param-style pairs, each evaluated once the names it uses are known."""
    out, todo = dict(env), {k.lower(): v for k, v in pairs}
    while todo:
        done = {}
        for k, v in todo.items():
            try:
                done[k] = _eval(v, out)
            except ValueError:
                pass
        if not done:
            raise ValueError(f"unresolved .param {', '.join(sorted(todo))}")
        out.update(done)
        todo = {k: v for k, v in todo.items() if k not in done}
    return out


def _um(v):
    """A W or L in um: a value under 1e-3 is in metres (W=0.42e-6); magic's w=420000u reads as
    0.42, already um."""
    return v * 1e6 if v < 1e-3 else v


def _device(name, nodes, model, kv, env):
    fet = "nfet" in model.lower() or "pfet" in model.lower()
    if not fet and ("w" not in kv or "l" not in kv):
        kv = {"w": "1", "l": "1", **kv}              # a passive's size does not change its class
    for k in ("w", "l"):
        if k not in kv:
            raise ValueError(f"{name}: no {k}=")
    out = [name, *nodes, model, f"w={_um(_eval(kv['w'], env)):.10g}",
           f"l={_um(_eval(kv['l'], env)):.10g}"]
    if fet:
        out.append(f"nf={max(1, round(_eval(kv.get('nf', '1'), env)))}")
    mult = kv.get("m", kv.get("mult", "1"))
    return " ".join(out + [f"m={max(1, round(_eval(mult, env)))}"])


def _card(line, env, names):
    """The card in the form suggest() reads, or None for one it does not (V, I, E, ... sources;
    an instance of a sub-circuit or model the netlist does not define)."""
    name = line.split()[0]
    kv = {k.lower(): v for k, v in _KV.findall(line)}
    words = _KV.sub(" ", line).split()
    letter = name[0].upper()
    if letter in "XM" and len(words) >= 3:
        model = next((i for i, w in enumerate(words) if "sky130_fd_pr" in w), None)
        if model is not None:           # the model, not the last word: magic leaves stray tokens
            return _device(name if letter == "X" else "X" + name, words[1:model], words[model],
                           kv, env)
        if IND_MODEL_RE.match(words[-1]):       # a spiral inductor: its geometry is its name
            return " ".join(words)
        if words[-1].lower() in names:
            return " ".join([name, *words[1:-1], names[words[-1].lower()]])
        return None
    if letter in STAND_IN and len(words) >= 3:
        return f"X{name} {words[1]} {words[2]} {STAND_IN[letter]} w=1 l=1"
    return None


def prepare(text):
    """(netlist text, notes): `text` with + continuations joined, every sub-circuit name in its
    .subckt case, a .subckt line's default parameters off it, w/l/nf/m evaluated (the global
    .param values and the sub-circuit's defaults; an instance's overrides are ignored) and ideal
    R/C/L cards as sky130 stand-ins (STAND_IN).  Comments (*.PININFO) and lines outside a
    sub-circuit are kept as they are.  The notes name each card left out.  Raises ValueError for
    a card it cannot evaluate."""
    lines = []
    for raw in text.splitlines():
        if raw.startswith("+") and lines:
            lines[-1] += " " + raw[1:]
        else:
            lines.append(raw)
    names, pairs = {}, []
    for line in lines:
        t = line.split()
        if t and t[0].lower() == ".subckt" and len(t) > 1:
            names[t[1].lower()] = t[1]
        elif t and t[0].lower() == ".param":
            pairs += _KV.findall(line)
    env = _params(pairs, {})
    out, notes, local = [], [], None
    for line in lines:
        t = line.split()
        head = t[0].lower() if t else ""
        if head == ".subckt":
            local = _params(_KV.findall(line), env)
            out.append(" ".join([".subckt", t[1], *_KV.sub(" ", line).split()[2:]]))
        elif head.startswith(".ends"):
            out.append(line)
            local = None
        elif local is None or not t or head.startswith(("*", ".")):
            out.append(line)
        else:
            card = _card(line, local, names)
            if card is None:
                notes.append(f"left out {t[0]} ({' '.join(t[1:])[:60]})")
            else:
                out.append(card)
    return "\n".join(out) + "\n", notes
