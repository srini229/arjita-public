### When Place & Legalize should start a KLayout window (sourced by
### sfp_place.tcl; plain Tcl, so it is testable without xschem).
#
#   trigger   "place" (Arjita > Place & Legalize, Ctrl+Shift+P),
#             "scratch" (Place & Legalize (from scratch)) or
#             "save" (auto place on save)
#   running   1 if the KLayout this xschem started is still alive -- it then
#             refreshes itself from the placement JSON it watches
#
# Only Place (either one) opens a window. A save never does: it just rewrites the
# placement files, which an open window picks up on its own.
proc sfp_should_launch {trigger running} {
    if {$running} { return 0 }
    return [expr {$trigger in {place scratch}}]
}
