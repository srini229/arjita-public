"""KLayout's Arjita menu: the order of its entries and the separators between its groups.

The entries are the macros' own menu items.  Each macro file names this menu (arjita_menu, titled
Arjita) and a group, so KLayout puts the entries there -- in macro-file order, a separator before
each group -- without this module, e.g. where only the router's macros are installed.  This puts
them in the order of the flow (GROUPS): an entry's own action is inserted at its place and the
item KLayout made for it is then removed, so the macro, its title and its shortcut are untouched.

KLayout drops and rebuilds its macro items when a macro file or the technology changes -- also
the ones moved here -- in its own order again; a poll (2 s) puts them back.  An entry of any other
macro that names this menu is kept, after the known groups.

Started by the autorun macro arjita_classes.lym; no logic lives there.  Every message goes to
stdout as one line starting "arjita-menu: " (a GUI KLayout's stdout is what the launcher's KLayout
tab shows)."""
import pya

MENU = "arjita_menu"                    # the top-level menu `Arjita`, as the macro files name it
# The entries by their titles (a macro's <description>), group by group: routing, the link to
# the schematic, the .arjita bundle.
GROUPS = (
    ("Generate Power Grid", "Create Corridor", "Route Net", "Route All Nets", "Route Hierarchy", "Nets Panel"),
    ("Link to Schematic...", "Open Schematic"),
    ("Export design (.arjita)",),
)
NATIVE_PREFIX = "macro_in_menu_"        # KLayout names a macro's item macro_in_menu_<file stem>
POLL_MS = 2000
PREFIX = "arjita-menu: "

_said = set()               # messages already printed (a poll repeats the same problem)


def say(text):
    """`text` as one line on stdout, once per distinct text.  Never raises."""
    try:
        if text not in _said:
            _said.add(text)
            print(PREFIX + " | ".join(l.strip() for l in str(text).splitlines() if l.strip()), flush=True)
    except Exception:
        pass


def _children(menu):
    """[(path, title)] of the menu's children in order; the title of a separator is None."""
    return [(p, None if menu.is_separator(p) else menu.action(p).title) for p in menu.items(MENU)]


def _ordered(entries):
    """`entries` ([(path, title)], no separators) as groups: GROUPS' entries that are there, in
    GROUPS' order, then the others as they come; no empty group."""
    known = {t for g in GROUPS for t in g}
    groups = [[e for t in g for e in entries if e[1] == t] for g in GROUPS]
    groups.append([e for e in entries if e[1] not in known])
    return [g for g in groups if g]


def _free(menu, name):
    """`name`, with underscores appended until no child of the menu has it."""
    while menu.is_valid(f"{MENU}.{name}"):
        name += "_"
    return name


def arrange(menu):
    """Put the Arjita menu in order: its entries by GROUPS, one separator between two groups and
    none elsewhere.  True when it had to change something; False also when there is no such menu
    (no macro of ours names it, or KLayout has not built its macro items yet)."""
    if not menu.is_valid(MENU):
        return False
    old = _children(menu)
    groups = _ordered([e for e in old if e[1] is not None])
    want = [t for i, g in enumerate(groups) for t in ([None] if i else []) + [e[1] for e in g]]
    if [t for _p, t in old] == want:
        return False
    # every entry anew at the end, by its own action, while the item it comes from still holds
    # that action (an action no item holds is destroyed); then what was there before goes
    for i, g in enumerate(groups):
        if i:
            menu.insert_separator(MENU + ".end", _free(menu, f"group_{i}"))
        for path, _title in g:
            name = path.rsplit(".", 1)[-1]
            if name.startswith(NATIVE_PREFIX):
                name = name[len(NATIVE_PREFIX):]
            menu.insert_item(MENU + ".end", _free(menu, name), menu.action(path))
    for path, _title in old:
        menu.delete_item(path)
    return True


def _tick():
    try:
        arrange(pya.Application.instance().main_window().menu())
    except Exception as e:          # a poll must never raise into KLayout's event loop
        say(f"menu not put in order: {type(e).__name__}: {e}")


def install():
    """Start the 2 s poll (a second call replaces the first) and order the menu once.  Nothing
    in batch mode (no main window)."""
    app = pya.Application.instance()
    if app.main_window() is None:
        return None
    old = getattr(app, "_arjita_menu_timer", None)
    if old is not None:
        old.stop()
    timer = pya.QTimer()
    timer.interval = POLL_MS
    timer.timeout = _tick
    app._arjita_menu_timer = timer          # held: a dropped timer stops
    timer.start()
    _tick()
    return timer
