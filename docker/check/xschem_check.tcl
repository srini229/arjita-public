# Run by flow.sh in the image's xschem (xschem --script, a schematic of ../demo
# loaded): the Arjita menu worked as its README says, each step by invoking the
# menu's own entry. What happened goes to $ARJITA_CHECK_OUT/xschem.json; xschem
# leaves once the KLayout it opened has finished its part (klayout_check.py), or
# after $ARJITA_CHECK_TIMEOUT seconds (540) and a minute more.
set check_out $::env(ARJITA_CHECK_OUT)
set check_res [dict create]
set check_tries 0

proc check_q {s} {
    return "\"[string map [list \\ \\\\ \" \\\" \n \\n \t \\t \r {}] $s]\""
}

proc check_end {{problem ""}} {
    global check_out check_res
    if {$problem ne ""} { dict set check_res error $problem }
    set parts {}
    dict for {k v} $check_res {
        if {$k eq "menu"} {
            set items {}
            foreach x $v { lappend items [check_q $x] }
            lappend parts "[check_q $k]: \[[join $items {, }]\]"
        } else {
            lappend parts "[check_q $k]: [check_q $v]"
        }
    }
    set f [open [file join $check_out xschem.json] w]
    puts $f "{[join $parts {, }]}"
    close $f
    xschem exit closewindow force
}

# The flow's one message window: "<title>: <text>", and the window closed ("" when none is up).
proc check_message {} {
    update
    if {![winfo exists .sfp_dialog]} { return "" }
    set t "[wm title .sfp_dialog]: [.sfp_dialog.m cget -text]"
    destroy .sfp_dialog
    return $t
}

proc check_begin {} {
    global check_tries
    if {[info procs sfp_place_menu] eq "" || [info procs arjita_menu] eq "" || [xschem get schname] eq ""} {
        if {[incr check_tries] > 100} { check_end "the Arjita menu did not load"; return }
        after 300 check_begin
        return
    }
    if {[catch {check_run} err]} { check_end "$err\n$::errorInfo" }
}

proc check_run {} {
    global check_res
    set m [arjita_menu]
    set labels {}
    for {set i 0} {$i <= [$m index end]} {incr i} {
        if {[$m type $i] ne "separator"} { lappend labels [$m entrycget $i -label] }
    }
    dict set check_res menu $labels

    if {$::env(ARJITA_CHECK_DETECT)} {
        $m invoke [$m index "Detect primitives"]
        dict set check_res detect [check_message]
    }

    # Place & Legalize...: its dialog comes up and waits; Place is pressed in it
    after 1000 {catch {.sfp_place.b.place invoke}}
    $m invoke [$m index "Place & Legalize..."]
    while {$::sfp_placing} { vwait ::sfp_place_done }
    dict set check_res place [check_message]
    check_wait_klayout 0
}

# KLayout routes and checks (klayout_check.py); it writes klayout.json when done.
proc check_wait_klayout {n} {
    global check_out check_res
    if {![file exists [file join $check_out klayout.json]]} {
        set limit [expr {[info exists ::env(ARJITA_CHECK_TIMEOUT)] ? $::env(ARJITA_CHECK_TIMEOUT) : 540}]
        if {$n > ($limit + 60) * 4} { check_end "KLayout did not finish in [expr {$limit + 60}] s"; return }
        after 250 [list check_wait_klayout [expr {$n + 1}]]
        return
    }
    if {[catch {
        if {$::env(ARJITA_CHECK_SAVE)} {
            # the tag it offers, accepted (Return in its prompt)
            proc ::sfp_ask {prompt preset} { return $preset }
            set m [arjita_menu]
            $m invoke [$m index "Save schematic as topology..."]
            dict set check_res save [check_message]
        }
    } err]} { check_end "$err\n$::errorInfo"; return }
    check_end
}

after 500 check_begin
