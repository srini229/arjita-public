### Arjita > Define Bus...: a bus (a named, ordered group of nets the router lays side by side) is
### stored as one entry of the schematic's route_bus property, in its K {} block:
###   route_bus="<name>:<net>,<net>,...@<pattern>[,w=<um>][,s=<um>][,layers=<bottom>-<top>][,tol=<um>][,shield=<net>][,room=<um>]"
### with several buses separated by ';'. Sourced by sfp_place.tcl, after arjita_classes.tcl, whose
### K-block reader/editor (the placer's one tokenizer, `circuit_classes kblock`) reads and writes
### the live block; this file only builds the route_bus value. The placer parses it
### (hier_place._floorplan_value) and the router checks what needs the PDK: the minimum width and
### spacing, the layer names, the pattern against the nets.

# --- the route_bus value (pure) --------------------------------------------------------------

# the options in their stored order, as keys of a bus spec
set arjita_bus_options {w s layers tol shield room}

# One bus's entry. spec is a dict: nets (a list) and pattern, then any of w s layers tol shield
# room; an absent or empty option is left out (the router's default).
proc arjita_bus_entry {name spec} {
    global arjita_bus_options
    set e "$name:[join [dict get $spec nets] ,]@[dict get $spec pattern]"
    foreach o $arjita_bus_options {
        if {[dict exists $spec $o] && [dict get $spec $o] ne ""} { append e ",$o=[dict get $spec $o]" }
    }
    return $e
}

# The route_bus value `old` (empty when there is none) with the bus `name` set to `spec`: its
# entry is replaced where it stands, or added after the others, which stay byte for byte.
proc arjita_bus_kvalue {old name spec} {
    set entry [arjita_bus_entry $name $spec]
    set parts [split $old ";"]
    set at -1
    for {set i 0} {$i < [llength $parts]} {incr i} {
        if {[string trim [lindex [split [lindex $parts $i] :] 0]] eq $name && [string first : [lindex $parts $i]] >= 0} {
            set at $i
            break
        }
    }
    if {$at >= 0} {
        return [join [lreplace $parts $at $at $entry] ";"]
    }
    if {[string trim $old] eq ""} { return $entry }
    return [expr {[string index $old end] eq ";" ? "$old$entry" : "$old;$entry"}]
}

# The spec of the bus `name` in a route_bus value, as arjita_bus_entry takes it (nets, pattern, and
# each option the entry has), or {} when the value has no such bus. The same splitting as
# arjita_bus_kvalue: entries on ';', the name before the first ':', the pattern after the '@'
# and the options on ','.
proc arjita_bus_parse {old name} {
    foreach part [split $old ";"] {
        set colon [string first : $part]
        if {$colon < 0 || [string trim [string range $part 0 $colon-1]] ne $name} { continue }
        lassign [split [string range $part $colon+1 end] @] nets rest
        set opts [split $rest ,]
        set spec [dict create nets [regexp -all -inline {[^,\s]+} $nets] pattern [string trim [lindex $opts 0]]]
        foreach o [lrange $opts 1 end] {
            lassign [split $o =] k v
            dict set spec [string trim $k] [string trim $v]
        }
        return $spec
    }
    return {}
}

# the names of the buses in a route_bus value, in order
proc arjita_bus_names {old} {
    set out {}
    foreach p [split $old ";"] {
        if {[string first : $p] > 0} { lappend out [string trim [lindex [split $p :] 0]] }
    }
    return $out
}

# The pattern of a preset for n nets: none S..S, edges GS..SG, every GSGS..SG.
proc arjita_bus_pattern {preset n} {
    set s [string repeat S $n]
    switch -- $preset {
        none { return $s }
        edges { return G${s}G }
        every { return G[string repeat SG $n] }
    }
    return -code error "unknown pattern preset '$preset'"
}

# --- checking the form (pure) ----------------------------------------------------------------
# The dialog checks what needs no PDK -- the shape of every field, finite numbers, the pattern
# against the nets. The minimum width and spacing, their grid (from layers.json), and whether
# the layers and nets exist, are the router's to refuse (it names the minimum and the nearest
# legal values).

# a name or net: no separator of the stored form, no blank, quote, brace or backslash
proc arjita_bus_token_ok {t} {
    return [regexp {^[^,;@=\s"{}\\]+$} $t]
}

# {problems spec} for the dialog's raw `form` (a dict of name nets pattern w s layers tol shield
# room, as typed). spec is for arjita_bus_kvalue and is only meaningful when there are no problems.
proc arjita_bus_check {form} {
    set problems {}
    set name [string trim [dict get $form name]]
    if {$name eq ""} {
        lappend problems "Give the bus a name."
    } elseif {![arjita_bus_token_ok $name] || [string first : $name] >= 0} {
        lappend problems "The name '$name' may not hold blanks or any of , ; @ : = \" { } \\."
    }
    set nets [regexp -all -inline {[^,\s]+} [dict get $form nets]]
    if {![llength $nets]} {
        lappend problems "Give the nets, in the order of the lines."
    }
    set seen {}
    foreach n $nets {
        if {![arjita_bus_token_ok $n]} {
            lappend problems "The net '$n' may not hold any of ; @ = \" { } \\."
        } elseif {$n in $seen} {
            lappend problems "The net '$n' is listed twice."
        }
        lappend seen $n
    }
    set pattern [string toupper [regsub -all {\s+} [dict get $form pattern] ""]]
    if {[string tolower $pattern] in {none edges every}} {
        # a preset word, as the stored form takes it: kept as typed, so it still fits when nets are added
        set pattern [regsub -all {\s+} [dict get $form pattern] ""]
    } elseif {$pattern eq ""} {
        lappend problems "Give the pattern: G (a shield line) and S (a net), e.g. GSGSG."
    } elseif {![regexp {^[GS]+$} $pattern]} {
        lappend problems "The pattern '[dict get $form pattern]' may hold only G and S."
    } elseif {[llength $nets]} {
        set s [string length [regsub -all G $pattern ""]]
        if {$s != [llength $nets]} {
            lappend problems "The pattern has $s S but there are [llength $nets] nets: each net is one S."
        }
    }
    set spec [dict create nets $nets pattern $pattern]
    foreach {key label min} {w Width positive s Spacing positive tol Tolerance zero room Room zero} {
        set v [string trim [dict get $form $key]]
        if {$v eq ""} { continue }
        if {![regexp {^(\d+\.?\d*|\.\d+)$} $v]} {
            lappend problems "$label '$v' is not a number in um."
            continue
        }
        regsub {^0+(?=\d)} $v "" x                  ;# expr reads 08 as a bad octal
        if {$min eq "positive" && $x == 0} {
            lappend problems "$label must be more than 0."
        } else {
            dict set spec $key $v
        }
    }
    set layers [string trim [dict get $form layers]]
    if {$layers ne ""} {
        if {![regexp {^\w+-\w+$} $layers]} {
            lappend problems "Layers '$layers' want <bottom>-<top>, e.g. M2-M3."
        } else {
            dict set spec layers $layers
        }
    }
    set shield [string trim [dict get $form shield]]
    if {$shield ne ""} {
        if {![arjita_bus_token_ok $shield]} {
            lappend problems "The shield net '$shield' may not hold blanks or any of , ; @ = \" { } \\."
        } else {
            dict set spec shield $shield
        }
    }
    return [list $problems $spec]
}

# --- the selection ---------------------------------------------------------------------------

# the lab= of the selected net labels and pins, once each, in the selection's order
proc arjita_bus_selected_nets {} {
    set nets {}
    foreach inst [xschem selected_set] {
        set lab [string trim [xschem getprop instance $inst lab]]
        if {$lab ne "" && $lab ni $nets} { lappend nets $lab }
    }
    return $nets
}

# --- the dialog ------------------------------------------------------------------------------

set arjita_bus_fields {name nets pattern w s layers tol shield room}

# {ok name spec}: the form for a bus, the nets prefilled. `old` is the schematic's route_bus value:
# its bus names are offered, and a name among them (picked or typed) loads that bus's values, so
# OK replaces it without dropping an option that is not retyped.
proc arjita_bus_dialog {nets old} {
    global arjita_bus_fields
    set names [arjita_bus_names $old]
    set ::arjita_bus_old $old
    set ::arjita_bus_lastname ""
    set w .arjita_bus
    arjita_dialog_open $w "Define Bus"
    unset -nocomplain ::arjita_bus_v
    foreach f $arjita_bus_fields { set ::arjita_bus_v($f) "" }
    set ::arjita_bus_v(nets) [join $nets ", "]
    set hint "A bus is a named group of nets the router lays side by side, in the order given. OK writes it into\
        this schematic's route_bus property (K {})."
    if {[llength $names]} {
        append hint "\nPick one of this schematic's buses ([join $names {, }]) to edit it; OK replaces it."
    }
    label $w.head -justify left -anchor w -wraplength 560 -text $hint
    pack $w.head -fill x -padx 10 -pady {10 6}
    set f $w.f
    frame $f
    set i 0
    foreach {key label note} {
        name Name {}
        nets Nets {in line order, separated by commas}
        pattern Pattern {G = shield line, S = net: one S per net; or none, edges, every}
        w Width {um; blank: the layer's minimum}
        s Spacing {um; blank: the router's default}
        layers Layers {bottom-top, e.g. M2-M3; blank: the router's pair}
        tol Tolerance {um, length match; blank: the router's default}
        shield {Shield net} {blank: VSS}
        room Room {um, for meanders; blank: the router's default; 0: no matching jogs}
    } {
        incr i
        if {$key eq "name"} {
            set ent [ttk::combobox $f.e$i -width 32 -textvariable ::arjita_bus_v(name) -values $names]
            foreach ev {<<ComboboxSelected>> <Return> <FocusOut>} { bind $ent $ev arjita_bus_load }
        } else {
            set ent [entry $f.e$i -width 34 -textvariable ::arjita_bus_v($key)]
        }
        grid [label $f.l$i -text $label -anchor w] $ent \
            [label $f.n$i -text $note -anchor w -foreground gray40] -sticky w -padx 4 -pady 1
        if {$key eq "pattern"} {
            frame $f.p
            foreach {preset text} {none None edges Edges every Every} {
                button $f.p.$preset -text $text -command [list arjita_bus_preset $preset]
                pack $f.p.$preset -side left -padx 1
            }
            incr i
            grid [label $f.l$i -text {}] $f.p -sticky w -padx 4
        }
    }
    pack $f -padx 10
    label $w.problems -foreground red3 -justify left -anchor w -wraplength 560
    pack $w.problems -fill x -padx 10 -pady 6
    frame $w.b
    button $w.b.ok -text OK -width 8 -command [list arjita_bus_dialog_ok $w]
    button $w.b.cancel -text Cancel -width 8 -command [list arjita_dialog_close $w {0 {}}]
    pack $w.b.ok $w.b.cancel -side left -padx 6
    pack $w.b -pady 8
    trace add variable ::arjita_bus_v write [list arjita_bus_dialog_check $w]
    arjita_bus_dialog_check $w
    return [arjita_dialog_wait $w]
}

proc arjita_bus_form {} {
    global arjita_bus_fields
    set form {}
    foreach f $arjita_bus_fields { dict set form $f $::arjita_bus_v($f) }
    return $form
}

# the pattern field set to a preset for the nets typed so far
proc arjita_bus_preset {preset} {
    set n [llength [regexp -all -inline {[^,\s]+} $::arjita_bus_v(nets)]]
    if {$n == 0} { return }
    set ::arjita_bus_v(pattern) [arjita_bus_pattern $preset $n]
}

# The name field, picked or typed (on Return or leaving the field, not on each key), names a bus
# the schematic has: its stored values fill the form. Once per name, so a loaded field edited
# afterwards is not loaded again over the edit.
proc arjita_bus_load {} {
    if {![info exists ::arjita_bus_v(name)]} { return }          ;# the dialog is closing
    set name [string trim $::arjita_bus_v(name)]
    if {$name eq $::arjita_bus_lastname} { return }
    set ::arjita_bus_lastname $name
    set spec [arjita_bus_parse $::arjita_bus_old $name]
    if {$spec eq ""} { return }
    foreach f {nets pattern w s layers tol shield room} {
        set v [expr {[dict exists $spec $f] ? [dict get $spec $f] : ""}]
        set ::arjita_bus_v($f) [expr {$f eq "nets" ? [join $v ", "] : $v}]
    }
}

proc arjita_bus_dialog_check {w args} {
    if {![winfo exists $w]} { return }
    lassign [arjita_bus_check [arjita_bus_form]] problems -
    $w.problems configure -text [join $problems "\n"]
    $w.b.ok configure -state [expr {[llength $problems] ? "disabled" : "normal"}]
}

proc arjita_bus_dialog_ok {w} {
    lassign [arjita_bus_check [arjita_bus_form]] problems spec
    if {[llength $problems]} { return }
    set name [string trim $::arjita_bus_v(name)]
    unset -nocomplain ::arjita_bus_v
    arjita_dialog_close $w [list 1 $name $spec]
}

# --- Define Bus... ---------------------------------------------------------------------------

proc arjita_define_bus {} {
    set title "Define Bus"
    if {[arjita_class_schematic $title] eq ""} { return }
    set block [xschem get schsymbolprop]
    if {[catch {dict get [arjita_kblock_read $block] props} props]} {
        sfp_show_message $title "The schematic's properties could not be read:\n$props"
        return
    }
    set old [expr {[dict exists $props route_bus] ? [dict get $props route_bus] : ""}]
    lassign [arjita_bus_dialog [arjita_bus_selected_nets] $old] ok name spec
    if {!$ok} { return }
    # the block may have changed while the dialog was open: edit what is there now
    set block [xschem get schsymbolprop]
    if {[catch {
        set cur [dict get [arjita_kblock_read $block] props]
        set old [expr {[dict exists $cur route_bus] ? [dict get $cur route_bus] : ""}]
        arjita_kblock_edit $block [list route_bus [arjita_bus_kvalue $old $name $spec]]
    } new]} {
        sfp_show_message $title "The bus was not written: $new"
        return
    }
    xschem push_undo
    xschem set schsymbolprop $new
    xschem set_modify 1
}

# Arjita > Define Bus..., below Circuit class
proc add_arjita_bus_menu {} {
    set m [arjita_menu]
    $m add command -label "Define Bus..." -command arjita_define_bus
}
