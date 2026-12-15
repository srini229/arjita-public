### Place & Legalize (sfp) -- xschem menu integration for the signal_flow_placer
### analytical placer (bench/circuits/xschem_place.py). Source it from
### xschemrc's user_startup_commands, after symm_shortcut.tcl:
###   set user_startup_commands {
###     source <signal_flow_placer>/bench/circuits/xschem_macros/symm_shortcut.tcl
###     source <signal_flow_placer>/bench/circuits/xschem_macros/sfp_place.tcl
###   }

# Paths derive from where this file sits in the checkout, so a copy of the
# repo anywhere (or installed in a container) needs no edits.
set sfp_circuits_dir [file dirname [file dirname [file normalize [info script]]]]
# the flow's own symbols (bench/circuits/xschem_symbols: ind_spiral.sym, the
# spiral inductor) -- on the library path, so a schematic finds them from
# any directory
if {[info exists XSCHEM_LIBRARY_PATH] &&
    [lsearch -exact [split $XSCHEM_LIBRARY_PATH :] [file join $sfp_circuits_dir xschem_symbols]] < 0} {
    append XSCHEM_LIBRARY_PATH :[file join $sfp_circuits_dir xschem_symbols]
}
set sfp_python "python3"
set sfp_script [file join $sfp_circuits_dir xschem_place.py]
set sfp_klayout [expr {[auto_execok klayout] ne "" ? [lindex [auto_execok klayout] 0] : "/usr/bin/klayout"}]
set sfp_klayout_macro [file join $sfp_circuits_dir klayout_macros sfp_build_pcells.py]
source [file join [file dirname [file normalize [info script]]] sfp_launch_policy.tcl]
source [file join [file dirname [file normalize [info script]]] arjita_link.tcl]
source [file join [file dirname [file normalize [info script]]] arjita_env.tcl]
source [file join [file dirname [file normalize [info script]]] arjita_bundle.tcl]
source [file join [file dirname [file normalize [info script]]] arjita_classes.tcl]
source [file join [file dirname [file normalize [info script]]] arjita_bus.tcl]
# the repo root, passed to the KLayout macro so it finds bench/circuits
set sfp_root [file dirname [file dirname $sfp_circuits_dir]]

proc sfp_show_message {title msg} {
    set w .sfp_dialog
    catch {destroy $w}
    toplevel $w
    wm title $w $title
    message $w.m -text $msg -width 500 -justify left
    pack $w.m -padx 12 -pady 10
    button $w.ok -text OK -command "destroy $w"
    pack $w.ok -pady 6
}

# Minimal single-line-string-field extractor for xschem_place.py's one-line
# `{"status": "ok", "key": "value", ...}` output -- xschem ships no JSON
# package, and this output's shape is fully controlled by xschem_place.py
# (plain json.dumps of a flat dict), so a substring search is safe here.
proc sfp_json_field {json_str key} {
    set marker "\"$key\": \""
    set idx [string first $marker $json_str]
    if {$idx < 0} { return "" }
    set start [expr {$idx + [string length $marker]}]
    set end [string first "\"" $json_str $start]
    return [string range $json_str $start [expr {$end - 1}]]
}

# Every instance's `symm` property (xschem's own, not carried by the SPICE
# netlist), written as a sidecar <netlist-stem>.symm.json xschem_place.py
# looks for by convention. Always (re)written, even empty, so a stale file
# from an earlier, differently-annotated version of this schematic never
# silently lingers and applies outdated constraints.
#
# Keyed by the RESOLVED netlist name (spiceprefix + instname), not the raw
# schematic instname: xschem's own instname property holds just "M2" (see
# actions.c:1631, which reconstructs `name=` directly from instname with no
# prefix), but the netlist's X-card is "X"+"M2"="XM2" (lvs_format's
# "@spiceprefix@name"). bench.circuits.sp2placement's parsed instance names
# come from the netlist, so a plain "M2" key would never match and
# build_outputs would reject the whole annotation as an unknown instance.
# An instance's spiceprefix: its own property, else its symbol template's
# default (`xschem translate` resolves that) -- an instance placed without the
# template copied in has it only there (ind_spiral.sym's X), and keyed without
# it, the placer drops its sidecar entries as an unknown device.
proc sfp_spiceprefix {iname} {
    set p [xschem getprop instance $iname spiceprefix]
    if {$p eq "" && ![catch {xschem translate $iname "@spiceprefix"} t] && $t ne "@spiceprefix"} {
        set p $t
    }
    return $p
}

proc sfp_write_symm_json {netlist_path} {
    set pairs {}
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        set val [xschem getprop instance $iname symm]
        if {$val ne ""} {
            set prefix [sfp_spiceprefix $iname]
            lappend pairs "\"$prefix$iname\": \"$val\""
        }
    }
    set symm_path "[file rootname $netlist_path].symm.json"
    set f [open $symm_path w]
    puts $f "\{[join $pairs ", "]\}"
    close $f
    return $symm_path
}

# Every instance's `interleave` property (a group name: the devices sharing
# it are drawn as ONE common-centroid cell, bench/circuits/interleave_groups.py)
# as <netlist-stem>.interleave.json, keyed like sfp_write_symm_json.
proc sfp_write_interleave_json {netlist_path} {
    set pairs {}
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        set val [xschem getprop instance $iname interleave]
        if {$val ne ""} {
            set prefix [sfp_spiceprefix $iname]
            lappend pairs "\"$prefix$iname\": \"$val\""
        }
    }
    set path "[file rootname $netlist_path].interleave.json"
    set f [open $path w]
    puts $f "\{[join $pairs ", "]\}"
    close $f
    # interleave_sym=1: the group's cell keeps its devices matched (mirrored
    # halves) -> <netlist-stem>.interleave_sym.json
    set syms {}
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        if {[string is true -strict [xschem getprop instance $iname interleave_sym]]} {
            set prefix [sfp_spiceprefix $iname]
            lappend syms "\"$prefix$iname\": 1"
        }
    }
    set f [open "[file rootname $netlist_path].interleave_sym.json" w]
    puts $f "\{[join $syms ", "]\}"
    close $f
    return $path
}

# Every FET's `gate_contacts` property (N: a multiplier array -- m>1 -- gets
# gate contacts on every N-th row, for when its poly columns' resistance
# matters; unset: the top row only) as <netlist-stem>.gate_contacts.json,
# keyed like sfp_write_symm_json.
proc sfp_write_gate_contacts_json {netlist_path} {
    set pairs {}
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        set val [xschem getprop instance $iname gate_contacts]
        if {[string is integer -strict $val] && $val > 0} {
            set prefix [sfp_spiceprefix $iname]
            lappend pairs "\"$prefix$iname\": $val"
        }
    }
    set path "[file rootname $netlist_path].gate_contacts.json"
    set f [open $path w]
    puts $f "\{[join $pairs ", "]\}"
    close $f
    return $path
}

# Ctrl+Shift+I: mark the selected devices as one interleaved group (asks for
# its name, offering the detected group's tag); "-" removes the mark; "<name>
# sym" also asks for matched devices (interleave_sym: mirrored halves)
proc sfp_interleave_selection {} {
    # devices only: a drag selection also takes net labels and pins
    set sel {}
    foreach inst [xschem selected_set] {
        if {[xschem getprop instance $inst lab] eq ""} { lappend sel $inst }
    }
    if {[llength $sel] == 0} {
        sfp_show_message "Interleave" "Select the devices to interleave first (a pair, a mirror)."
        return
    }
    set preset [xschem getprop instance [lindex $sel 0] interleave]
    if {$preset eq ""} {
        set topo [xschem getprop instance [lindex $sel 0] topo]
        set preset [string tolower [lindex [split [lindex [split $topo ,] 0] :] 0]]
    }
    if {$preset ne "" && [string is true -strict [xschem getprop instance [lindex $sel 0] interleave_sym]]} {
        append preset " sym"
    }
    set answer [string trim [sfp_ask "Interleave group name (- to remove; add \" sym\" for matched devices):" $preset]]
    if {$answer eq ""} { return }
    set val [lindex $answer 0]
    set sym [expr {[lindex $answer 1] eq "sym"}]
    foreach inst $sel {
        if {$val eq "-"} {
            xschem setprop instance $inst interleave
            xschem setprop instance $inst interleave_sym
        } else {
            xschem setprop instance $inst interleave $val
            if {$sym} {
                xschem setprop instance $inst interleave_sym 1
            } else {
                xschem setprop instance $inst interleave_sym
            }
        }
    }
    xschem redraw
    puts "interleave=[expr {$val eq {-} ? {(removed)} : $val}][expr {$sym && $val ne {-} ? { (matched devices)} : {}}] on: $sel"
}

# Each instance's schematic canvas position (x0, y0), written as a sidecar
# <netlist-stem>.seed.json xschem_place.py uses as a SEED for its own NLP
# optimization's starting point -- not a literal placement (the optimizer
# stays free to move everything); it just replaces random noise with the
# schematic's actual relative arrangement when one is available. Same
# keying convention as sfp_write_symm_json (spiceprefix + instname, to
# match the netlist's X-card names) and same always-(re)written-even-if-
# trivial policy so a stale seed from an earlier schematic layout never
# silently lingers.
proc sfp_write_seed_json {netlist_path} {
    set pairs {}
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        set coord [xschem instance_coord $iname]
        if {[llength $coord] < 4} { continue }
        set x0 [lindex $coord 2]
        set y0 [lindex $coord 3]
        set prefix [sfp_spiceprefix $iname]
        lappend pairs "\"$prefix$iname\": \[$x0, $y0\]"
    }
    set seed_path "[file rootname $netlist_path].seed.json"
    set f [open $seed_path w]
    puts $f "\{[join $pairs ", "]\}"
    close $f
    return $seed_path
}

# Every net LABEL instance's `pwr_grid` property (set the same way `symm=`
# is set on a device instance, but here on a net label's own property
# string, e.g. "name=l1 lab=DVDD pwr_grid=1") -- written as a sidecar
# <netlist-stem>.pwr_grid.json naming every net that should get a power
# grid strap mesh generated for it. Unlike sfp_write_symm_json/
# sfp_write_display_names_json, this is keyed by NET name, not instance
# name: a net label's `lab` property IS the net's own name already (nets
# have no spiceprefix -- that only applies to device instances' X-cards),
# and xschem may place several label instances carrying the same net
# (e.g. one per pin a long rail happens to touch), so nets are
# de-duplicated here rather than carried through as one entry per label
# instance. A label's `shield=<quiet net>` (e.g. "lab=VBP1 pwr_grid=1
# shield=VSS") is written beside them as a [net, quiet] pair: Generate Power
# Grid draws lines of the quiet net beside the net's straps. Same
# always-(re)written policy as the other sfp_write_*_json procs so a stale
# list from an earlier schematic version never lingers.
proc sfp_write_pwr_grid_json {netlist_path} {
    set nets {}
    set shields {}
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        set lab [xschem getprop instance $iname lab]
        if {$lab eq ""} { continue }
        # shield=<quiet net>: lines of the quiet net beside this net's grid
        # straps (both nets need pwr_grid=1); a conflict is xschem_place.py's
        set quiet [xschem getprop instance $iname shield]
        if {$quiet ne "" && [lsearch -exact $shields [list $lab $quiet]] < 0} {
            lappend shields [list $lab $quiet]
        }
        set want [xschem getprop instance $iname pwr_grid]
        if {$want eq "" || $want eq "0"} { continue }
        if {[lsearch -exact $nets $lab] < 0} {
            lappend nets $lab
        }
    }
    set quoted {}
    foreach n $nets {
        lappend quoted "\"$n\""
    }
    set pairs {}
    foreach p $shields {
        lappend pairs "\[\"[lindex $p 0]\", \"[lindex $p 1]\"\]"
    }
    set grid_path "[file rootname $netlist_path].pwr_grid.json"
    set f [open $grid_path w]
    puts $f "\{\"nets\": \[[join $quoted ", "]\], \"shield\": \[[join $pairs ", "]\]\}"
    close $f
    return $grid_path
}

# Maps each instance's RESOLVED netlist name (spiceprefix + instname, e.g.
# "XM2") to the raw schematic instname actually shown on the canvas (e.g.
# "M2"), written as a sidecar <netlist-stem>.display_names.json.
# xschem's `spiceprefix=X` convention (set on every sky130 FET/res/cap
# symbol here) makes the netlist -- and so the whole downstream placer/
# router pipeline, which is keyed by netlist name for correctness -- see
# "XM2" where the schematic shows "M2". Without this map, the GDS wrapper
# cell xschem_place.py/sfp_build_pcells.py name after each instance carries
# that prefix through to the KLayout canvas, so a device there never
# matches what the schematic calls it. Same always-(re)written policy as
# sfp_write_symm_json/sfp_write_seed_json.
proc sfp_write_display_names_json {netlist_path} {
    set pairs {}
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        set prefix [sfp_spiceprefix $iname]
        lappend pairs "\"$prefix$iname\": \"$iname\""
    }
    set names_path "[file rootname $netlist_path].display_names.json"
    set f [open $names_path w]
    puts $f "\{[join $pairs ", "]\}"
    close $f
    return $names_path
}

# Directory for every generated file: $sfp_work_dir if it's absolute (one
# shared place), else that name under the schematic's own directory.
set sfp_work_dir "arjita_work"

proc sfp_work_dir_path {sch} {
    global sfp_work_dir
    if {[file pathtype $sfp_work_dir] eq "absolute"} {
        return $sfp_work_dir
    }
    return [file join [file dirname [file normalize $sch]] $sfp_work_dir]
}

proc sfp_work_dir {sch} {
    set d [sfp_work_dir_path $sch]
    file mkdir $d
    return $d
}

# The KLayout this xschem started for each schematic: {pid launch-time-s},
# keyed by the normalized schematic path.
array set sfp_klayout_launch {}
set sfp_launch_grace_s 30
proc sfp_now_s {} { return [clock seconds] }

# The pid of the KLayout this xschem started for `sch`, if it is alive; else "".
proc sfp_launched_pid {sch} {
    global sfp_klayout_launch
    set k [file normalize $sch]
    if {![info exists sfp_klayout_launch($k)]} { return "" }
    set pid [lindex $sfp_klayout_launch($k) 0]
    return [expr {[catch {exec kill -0 $pid}] ? "" : $pid}]
}

# A KLayout to send this schematic's placements to: one linked to it (a
# fresh heartbeat in its work directory's mailbox naming it), or the one
# this xschem started for it, alive and launched under
# $sfp_launch_grace_s ago (it beats within seconds once linked; a pid that
# never does -- its link failed, or the pid is reused -- launches again).
proc sfp_klayout_running {work_dir sch} {
    global sfp_klayout_launch sfp_launch_grace_s
    set k [file normalize $sch]
    if {[info exists sfp_klayout_launch($k)]
        && [sfp_now_s] - [lindex $sfp_klayout_launch($k) 1] <= $sfp_launch_grace_s
        && [sfp_launched_pid $sch] ne ""} { return 1 }
    set hb [arjita_peer $work_dir [arjita_klayout_role $sch]]
    return [expr {$hb ne "" && [dict exists $hb schematic]
                  && [file normalize [dict get $hb schematic]] eq $k}]
}

# Start KLayout on the live-PCell macro for this schematic's placement (the
# JSON need not exist yet: the macro builds it when xschem says it is ready).
proc sfp_launch_klayout {placement_json work_dir sch} {
    global sfp_klayout sfp_klayout_macro sfp_klayout_launch sfp_root
    # Redirected to a log file (not just backgrounded with &): exec on a
    # backgrounded command returns immediately, before klayout has even
    # finished starting, so this catch only ever reports a launch failure
    # (binary not found, bad args) -- it cannot catch a macro exception
    # that kills klayout moments later. The log is what shows that.
    set log_path [file join $work_dir "klayout_launch.log"]
    # PYTHONUNBUFFERED=1 for KLayout only (its embedded Python block-buffers
    # the log otherwise): set around the exec, xschem's own value restored
    set had_unbuf [info exists ::env(PYTHONUNBUFFERED)]
    if {$had_unbuf} { set old_unbuf $::env(PYTHONUNBUFFERED) }
    set ::env(PYTHONUNBUFFERED) 1
    # and this checkout's $HANAN_ROUTER_DIR etc. (arjita_env.tcl), for KLayout only
    set err [catch {
        arjita_with_repo_env $sfp_root {
            exec $sfp_klayout -e -rd placement_json=$placement_json \
                -rd schematic=[file normalize $sch] -rd sfp_root=$sfp_root \
                -rr $sfp_klayout_macro > $log_path 2>@1 &
        }
    } launch_result]
    if {$had_unbuf} { set ::env(PYTHONUNBUFFERED) $old_unbuf } else { unset ::env(PYTHONUNBUFFERED) }
    if {$err} {
        sfp_show_message "sfp: klayout launch failed" \
            "Could not launch klayout:\n$launch_result\n\n(is 'klayout' on \$PATH for xschem's own environment?)"
        return 0
    }
    set sfp_klayout_launch([file normalize $sch]) [list $launch_result [sfp_now_s]]
    puts "sfp: klayout launched (pid $launch_result), log: $log_path"
    return 1
}

# trigger: "place" (menu / Ctrl+Shift+P) or "save" (auto place on save) --
# see sfp_should_launch for when each one opens a KLayout window.
# Netlist the live schematic in LVS mode (active .subckt/.ends, simpler
# lvs_format= device lines -- bench.circuits.sp2placement.parse_subckt needs
# the .subckt line) into <work_dir>/<schematic>.sp; the user's own netlisting
# mode is restored. `xschem netlist` netlists the in-memory schematic, so
# unsaved edits are included. Returns the netlist path, or "" after showing
# the error -- or, given `errVar`, after setting the caller's variable of
# that name to it instead of showing it.
proc sfp_lvs_netlist {sch work_dir {errVar ""}} {
    global lvs_netlist
    set netlist_path [file join $work_dir "[file rootname [file tail $sch]].sp"]
    set save_lvs $lvs_netlist
    set save_netlist_type [xschem get netlist_type]
    set lvs_netlist 1
    xschem set netlist_type spice
    set err [catch {xschem netlist -noalert $netlist_path} netlist_result]
    set lvs_netlist $save_lvs
    xschem set netlist_type $save_netlist_type
    if {$err} {
        if {$errVar ne ""} {
            upvar 1 $errVar e
            set e "xschem netlist failed:\n$netlist_result"
        } else {
            sfp_show_message "sfp: netlist failed" "xschem netlist failed:\n$netlist_result"
        }
        return ""
    }
    return $netlist_path
}

set sfp_placing 0
set sfp_place_queued ""
# the running placement's pipe, "" when none (sfp_stop_placement ends it)
set sfp_place_chan ""
# the `after` id of a queued re-place about to start, "" when none
set sfp_place_after ""

# `pids` and every process below them (from ps), so a placer's forked
# children are found by pid -- never by process group: an xschem-started
# KLayout shares xschem's group.
proc sfp_process_tree {pids} {
    if {[catch {exec ps -e -o pid= -o ppid=} table]} { return $pids }
    set kids [dict create]
    foreach {p pp} [regexp -all -inline {\d+} $table] { dict lappend kids $pp $p }
    set out {}
    set todo $pids
    while {[llength $todo]} {
        set p [lindex $todo 0]
        set todo [lrange $todo 1 end]
        if {$p in $out} { continue }
        lappend out $p
        if {[dict exists $kids $p]} { lappend todo {*}[dict get $kids $p] }
    }
    return $out
}

# Stop the running placement, if any (the Arjita launcher calls it before it
# saves, quits or discards the working folder the placer writes into): the
# placer and everything it started (the race's forked placers) are stopped
# first -- so none forks again unseen -- then killed, by pid. A queued
# re-place is dropped (also one about to start), and no message is shown.
# 1 if a placement was running or about to start.
proc sfp_stop_placement {} {
    global sfp_placing sfp_place_chan sfp_place_queued sfp_place_done sfp_place_after
    set sfp_place_queued ""
    set pending 0
    if {[info exists sfp_place_after] && $sfp_place_after ne ""} {
        after cancel $sfp_place_after
        set sfp_place_after ""
        set pending 1
    }
    if {$sfp_place_chan eq ""} {
        set sfp_placing 0
        return $pending
    }
    set chan $sfp_place_chan
    set sfp_place_chan ""
    catch {fileevent $chan readable {}}
    set stopped {}
    while 1 {
        set new {}
        foreach p [sfp_process_tree [pid $chan]] {
            if {$p ni $stopped} { lappend new $p }
        }
        if {![llength $new]} { break }
        foreach p $new { catch {exec kill -STOP $p} }
        lappend stopped {*}$new
    }
    foreach p $stopped { catch {exec kill -KILL $p} }
    fconfigure $chan -blocking 1
    catch {close $chan}                 ;# reaps the placer
    set sfp_placing 0
    set sfp_place_done 1
    puts "sfp: placement stopped"
    return 1
}

# Extra xschem_place.py options for every placement, e.g. in xschemrc after
# sourcing this file: set sfp_place_args {--preset compact --starts 4}
# (the tuned small-area setting with symmetry constraints off, and four
# parallel global-placement starts). The placer's default preset is
# compact_sym (the same tuned with them on); --preset stock: the untuned one.
if {![info exists sfp_place_args]} { set sfp_place_args {} }

# How hard the placer tries (xschem_place.py --effort auto/fast/normal/high: its
# parallel starts and the CP-SAT repack), chosen in the Place & Legalize
# dialog; set it
# in xschemrc for another default. A save's automatic placement runs fast
# once there is a layout to update -- it should not hold the next edit up.
if {![info exists sfp_place_effort]} { set sfp_place_effort auto }

proc sfp_place_current_schematic {{trigger place}} {
    global lvs_netlist sfp_python sfp_script sfp_place_args sfp_place_effort
    global sfp_placing sfp_place_output sfp_place_queued

    if {$sfp_placing} {
        # one placement at a time: re-place once the running one finishes
        # (a Place request wins over a save, so a window still opens)
        # (a from-scratch request wins over both: the user asked for it)
        if {$trigger eq "scratch" || $sfp_place_queued ni {place scratch}} { set sfp_place_queued $trigger }
        puts "sfp: a placement is still running -- will re-place when it finishes"
        return
    }

    set sch [xschem get schname]
    if {$sch eq ""} {
        sfp_show_message "sfp: error" "No schematic is currently open."
        return
    }

    # `xschem netlist` netlists the live in-memory schematic (not a re-read
    # of the file on disk), so unsaved edits are captured correctly with no
    # save-first requirement.
    #
    # Everything generated -- netlist, sidecar JSONs, xschem_place.py's
    # outputs (all written beside the netlist), the KLayout launch log --
    # goes in the work directory, not beside the schematic.
    set work_dir [sfp_work_dir $sch]
    set netlist_path [sfp_lvs_netlist $sch $work_dir]
    if {$netlist_path eq ""} { return }

    sfp_write_symm_json $netlist_path
    sfp_write_interleave_json $netlist_path
    sfp_write_gate_contacts_json $netlist_path
    sfp_write_seed_json $netlist_path
    sfp_write_display_names_json $netlist_path
    sfp_write_pwr_grid_json $netlist_path

    # A fixed output name, so KLayout can be started BEFORE placing: its
    # start-up (a second or two) then overlaps the placement (several
    # seconds) instead of following it, and the window builds as soon as the
    # placement JSON is written (it shows the previous placement, if any,
    # until then).
    set gds_out [file join $work_dir "[file rootname [file tail $sch]]_placed.gds"]
    set json_out "[file rootname $gds_out].sfp_pcells.json"
    set running [sfp_klayout_running $work_dir $sch]
    set launched 0
    if {[sfp_should_launch $trigger $running]} {
        set launched [sfp_launch_klayout $json_out $work_dir $sch]
    }

    # The placer runs in the background (a pipe read by fileevent), so xschem
    # stays usable while it works -- a synchronous exec froze the editor for
    # the whole placement (41 s for an m=20 tail on save). 2>@1 merges stderr
    # into the output: the placer logs informational warnings there.
    set cmd [list $sfp_python $sfp_script $netlist_path --out $gds_out --sch-dir [file dirname [file normalize $sch]]]
    # Incremental by default: the linked KLayout writes what its layout shows
    # now (hand moves included); a missing file makes the placer start from
    # scratch. "scratch" re-places everything.
    set state [file join $work_dir link "layout_state-[file rootname [file tail $sch]].json"]
    set previous [expr {$trigger ne "scratch" && [file isfile $state]}]
    # The dialog's effort, but fast for a save that places incrementally: the
    # first save (no layout yet) places from scratch at the dialog's effort.
    # Before sfp_place_args: an --effort (or --starts, --repack) there wins.
    lappend cmd --effort [expr {$trigger eq "save" && $previous ? "fast" : $sfp_place_effort}]
    set cmd [concat $cmd $sfp_place_args]
    set mode eco
    if {$trigger eq "scratch"} {
        set mode scratch
        lappend cmd --from-scratch
    } elseif {$previous} {
        lappend cmd --previous $state
    }
    if {[catch {open "|$cmd 2>@1" r} chan]} {
        sfp_show_message "sfp: placement failed" "Could not start the placer:\n$chan"
        return
    }
    fconfigure $chan -blocking 0
    set sfp_placing 1
    set ::sfp_place_chan $chan
    set sfp_place_output ""
    fileevent $chan readable [list sfp_place_finished $chan $running $launched $work_dir $netlist_path \
        [file normalize $sch] $json_out $mode]
    puts "sfp: placing in the background ..."
}

# fileevent handler of the background placer: collects its output, and at
# EOF reports the result like the synchronous version did, then starts a
# placement queued by a save that came in meanwhile.
proc sfp_place_finished {chan running launched {work_dir ""} {netlist ""} {sch ""} {json_out ""} {mode eco}} {
    global sfp_placing sfp_place_output sfp_place_queued sfp_place_done
    append sfp_place_output [read $chan]
    if {![eof $chan]} { return }
    fconfigure $chan -blocking 1
    # close raises on the placer's non-zero exit (xschem_place.py exits 1 on
    # failure); the output collected above still carries what it printed
    set err [catch {close $chan}]
    set result $sfp_place_output
    set sfp_placing 0
    set ::sfp_place_chan ""
    set sfp_place_done 1

    # the placer's json.dumps escapes non-ASCII (\u00e9): decoded for display
    set gds_path [arjita_json_unescape [sfp_json_field $result "gds"]]
    set placement_json_path [sfp_json_field $result "placement_json"]
    if {$err || $placement_json_path eq ""} {
        # the placer's own one-line reason (SFP_ERROR: ...) if it gave one; the
        # whole log goes to the terminal
        puts $result
        set msg [string range $result end-3000 end]
        foreach line [split $result "\n"] {
            if {[string match "SFP_ERROR: *" $line]} { set msg [string range $line 11 end] }
        }
        sfp_show_message "sfp: placement failed" $msg
    } else {
        puts "sfp: placed -> $gds_path"
        # the linked (or just-launched) KLayout rebuilds from it. Sent even
        # before that KLayout's first heartbeat: the inbox keeps it until
        # the window reads it. The path is xschem's own (the same file the
        # placer wrote), not the one it printed: that is JSON-escaped.
        if {$json_out eq ""} { set json_out $placement_json_path }
        if {($running || $launched) && $work_dir ne ""} {
            # the schematic: several can share the work dir's mailbox
            arjita_send $work_dir klayout placement_ready [dict create \
                placement_json $json_out mode $mode netlist $netlist schematic $sch]
        }
        if {$running} {
            # this schematic's KLayout: the one we started for it, else the
            # linked one whose heartbeat counted it as running
            set pid [sfp_launched_pid $sch]
            if {$pid eq "" && $work_dir ne "" && $sch ne ""} {
                set hb [arjita_peer $work_dir [arjita_klayout_role $sch]]
                if {$hb ne "" && [dict exists $hb pid]} { set pid [dict get $hb pid] }
            }
            set who [expr {$pid ne "" ? " (pid $pid)" : ""}]
            set note "Already-open KLayout window$who will refresh in place."
        } elseif {$launched} {
            set note "Opening live, editable PCell instances in KLayout..."
        } else {
            set note "KLayout is not open -- Arjita > Place & Legalize (Ctrl+Shift+P) opens it."
        }
        sfp_show_message "sfp: placed" "Wrote:\n$gds_path\n\n$note"
    }
    if {[info exists sfp_place_queued] && $sfp_place_queued ne ""} {
        set trigger $sfp_place_queued
        set sfp_place_queued ""
        set ::sfp_place_after [after idle [list sfp_place_queued_run $trigger]]
    }
}

proc sfp_place_queued_run {trigger} {
    set ::sfp_place_after ""
    sfp_place_current_schematic $trigger
}

# Every way out of xschem (Quit, closing its last window, `exit` on its
# console) ends in Tcl's exit: a running placement is stopped first, so its
# placer does not outlive xschem and write into a folder nobody watches.
# tclreadline (xschem's terminal prompt, use_tclreadline) wraps exit to save
# its history and restore the terminal only when exit is not already a proc;
# this proc stands in its way, so it does both itself -- else the terminal
# xschem was started from is left raw, with no echo, until `reset`.
# --- Arjita > Place & Legalize... (Ctrl+Shift+P) ---------------------------
# What xschem_place.py --effort takes, and what each means (the dialog's
# drop-down and the line beside it).
set sfp_efforts {
    auto   "high up to 300 devices, normal above"
    fast   "4 starts, no repack"
    normal "8 starts, 5 s repack"
    high   "32 starts, 20 s repack"
}

proc sfp_effort_hint {} {
    global sfp_efforts sfp_place_effort sfp_place_effort_hint
    set sfp_place_effort_hint [expr {[dict exists $sfp_efforts $sfp_place_effort]
                                     ? [dict get $sfp_efforts $sfp_place_effort] : ""}]
}

# The dialog: {1 <from scratch: 0 | 1>} on Place, {0 {}} on Close. Auto place
# on save and the effort are the session's settings ($sfp_auto_place_on_save,
# $sfp_place_effort): they change as they are ticked and chosen, and Close
# keeps them. From scratch is this one placement's: off at every opening.
proc sfp_place_dialog {} {
    global sfp_efforts
    set w .sfp_place
    if {[winfo exists $w]} {                ;# already open: one answer is enough
        raise $w
        return {0 {}}
    }
    arjita_dialog_open $w "Place & Legalize"
    set ::sfp_place_scratch 0
    sfp_effort_hint
    frame $w.f
    checkbutton $w.f.auto -text "Auto place on save" -variable sfp_auto_place_on_save -anchor w
    frame $w.f.e
    label $w.f.e.l -text "Effort:"
    ttk::combobox $w.f.e.c -textvariable sfp_place_effort -values [dict keys $sfp_efforts] \
        -state readonly -width 8
    label $w.f.e.hint -textvariable sfp_place_effort_hint -anchor w
    bind $w.f.e.c <<ComboboxSelected>> sfp_effort_hint
    pack $w.f.e.l $w.f.e.c $w.f.e.hint -side left -padx {0 6}
    checkbutton $w.f.scratch -text "From scratch" -variable sfp_place_scratch -anchor w
    pack $w.f.auto $w.f.e $w.f.scratch -side top -fill x -pady 3
    pack $w.f -side top -fill x -padx 14 -pady {12 6}
    frame $w.b
    button $w.b.place -text "Place" -default active \
        -command {arjita_dialog_close .sfp_place [list 1 $::sfp_place_scratch]}
    button $w.b.close -text "Close" -command [list arjita_dialog_close $w {0 {}}]
    pack $w.b.place $w.b.close -side left -padx 6
    pack $w.b -side top -pady {6 12}
    bind $w <Return> [list $w.b.place invoke]
    bind $w <Escape> [list $w.b.close invoke]
    # over the xschem window, not where the window manager happens to put it
    set top [winfo toplevel [xschem get current_win_path]]
    catch {wm transient $w $top}
    catch {tk::PlaceWindow $w widget $top}
    focus $w.b.place
    return [arjita_dialog_wait $w]
}

proc sfp_place_menu {} {
    lassign [sfp_place_dialog] ok scratch
    if {$ok} { sfp_place_current_schematic [expr {$scratch ? "scratch" : "place"}] }
}

if {[info commands ::sfp_exit_orig] eq ""} {
    rename ::exit ::sfp_exit_orig
}
proc ::exit {args} {
    catch { sfp_stop_placement }
    if {[namespace exists ::tclreadline]} {
        catch { ::tclreadline::readline write [::tclreadline::HistoryFileGet] }
        catch { ::tclreadline::readline reset-terminal }
    }
    uplevel 1 [linsert $args 0 ::sfp_exit_orig]
}

# --- Detect primitives ----------------------------------------------------
# Topologies (bench/circuits/topology.py, patterns in topologies.yaml: the
# built-ins, ~/.config/sfp/topologies.yaml and a topologies.yaml next to the
# schematic) are written into each instance's `topo` property ("DP1:a", "CM1:ref,DIO",
# ...) -- saved with the schematic -- and each group is highlighted in its
# own colour, until the same menu entry (a tick, Ctrl+Shift+D) clears the
# detection again.

# drop every instance's `topo` tag (from an earlier detection)
proc sfp_clear_topo_tags {} {
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        if {[xschem getprop instance $iname topo] ne ""} {
            xschem setprop -fast instance $iname topo
        }
    }
}

# symm= values Detect primitives wrote (marked symm_auto=1) -- never the
# user's own
proc sfp_clear_auto_symm {} {
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        if {[xschem getprop instance $iname symm_auto] ne ""} {
            xschem setprop -fast instance $iname symm
            xschem setprop -fast instance $iname symm_auto
        }
    }
}

# undo a detection -- highlights, topo tags, detected symmetry
proc sfp_clear_primitives {} {
    sfp_clear_topo_tags
    sfp_clear_auto_symm
    xschem unhilight_all
}

# 1 if the open schematic carries a detection: a topo tag, or a symm= that
# Detect primitives wrote
proc sfp_primitives_detected {} {
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        if {[xschem getprop instance $iname topo] ne ""
            || [xschem getprop instance $iname symm_auto] ne ""} { return 1 }
    }
    return 0
}

# The tick of Arjita > Detect primitives: off until the entry (or
# Ctrl+Shift+D) has detected on the open schematic in this session, and off
# again once it has cleared. Tags a schematic was saved with do not tick it:
# nothing is highlighted then, and the next click detects afresh. Kept per
# schematic (by path) and put on the menu each time it opens, so another tab,
# or a file opened next, shows its own.
set sfp_primitives_on 0
if {![info exists sfp_primitives_by_sch]} { set sfp_primitives_by_sch [dict create] }

# 1 if this session's detection is on the open schematic (and its tags are
# still there)
proc sfp_primitives_shown {} {
    global sfp_primitives_by_sch
    set sch [xschem get schname]
    return [expr {[dict exists $sfp_primitives_by_sch $sch] && [dict get $sfp_primitives_by_sch $sch]
                  && [sfp_primitives_detected]}]
}

proc sfp_primitives_sync {} {
    set ::sfp_primitives_on [sfp_primitives_shown]
}

# Arjita > Detect primitives (Ctrl+Shift+D): detects, or clears the detection
# it made.
proc sfp_toggle_primitives {} {
    global sfp_primitives_by_sch
    set sch [xschem get schname]
    if {[sfp_primitives_shown]} {
        sfp_clear_primitives
        dict unset sfp_primitives_by_sch $sch
    } else {
        dict set sfp_primitives_by_sch $sch [lindex [sfp_detect_primitives] 0]
    }
    sfp_primitives_sync
}

# Returns {1 ""} when the detection ran, {0 <why>} when it failed. Mode "quiet" (Apply class
# setup) shows no dialog at all -- no summary, and a failure is only returned, for the caller's
# own message (one message window is shared: a second one would close it).
proc sfp_detect_primitives {{mode ""}} {
    global sfp_python sfp_circuits_dir
    set quiet [expr {$mode eq "quiet"}]
    set sch [xschem get schname]
    if {$sch eq ""} {
        if {!$quiet} { sfp_show_message "sfp: error" "No schematic is currently open." }
        return [list 0 "No schematic is currently open."]
    }
    if {$quiet} {
        set netlist_path [sfp_lvs_netlist $sch [sfp_work_dir $sch] why]
    } else {
        set netlist_path [sfp_lvs_netlist $sch [sfp_work_dir $sch]]
    }
    if {$netlist_path eq ""} { return [list 0 [expr {$quiet ? $why : "the netlist failed"}]] }
    set script [file join $sfp_circuits_dir topology.py]
    set cmd [list $sfp_python $script --tcl]
    set local [file join [file dirname $sch] topologies.yaml]
    if {[file exists $local]} { lappend cmd --patterns $local }
    if {[catch {exec {*}$cmd $netlist_path 2>@1} out]} {
        if {!$quiet} { sfp_show_message "sfp: detect primitives failed" $out }
        return [list 0 $out]
    }
    # netlist names (spiceprefix + instname, e.g. XM2) -> schematic instnames
    set names [dict create]
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        set iname [lindex $line 0]
        dict set names "[sfp_spiceprefix $iname]$iname" $iname
    }
    sfp_clear_topo_tags
    sfp_clear_auto_symm
    xschem unhilight_all fast
    set summary {}
    set symm_recs [dict create]
    # one colour per group: xschem's hilight_color sets the colour of the NEXT
    # highlight only, and incr_hilight (on by default) advances it after each
    # one -- so set it per device, with incr_hilight off meanwhile. A negative
    # value picks layer -v itself (a value >= 0 is the v-th "active" layer,
    # some of which draw white or grey): magenta, yellow, green, red, orange,
    # aqua, pink.
    set palette {-10 -8 -4 -7 -21 -17 -15}
    set colour 0
    set incr_save [expr {[info exists ::incr_hilight] ? $::incr_hilight : 1}]
    set ::incr_hilight 0
    foreach line [split $out "\n"] {
        set f [split $line "\t"]
        switch -- [lindex $f 0] {
            topo {
                if {[dict exists $names [lindex $f 1]]} {
                    xschem setprop -fast instance [dict get $names [lindex $f 1]] topo [lindex $f 2]
                }
            }
            group {
                set devs {}
                foreach d [lindex $f 3] {
                    if {[dict exists $names $d]} { lappend devs [dict get $names $d] }
                }
                foreach d $devs {
                    xschem set hilight_color [lindex $palette [expr {$colour % [llength $palette]}]]
                    xschem hilight_instname -fast $d
                }
                incr colour
                lappend summary "[lindex $f 1]  [lindex $f 4]: [join $devs {, }]"
            }
            symm {
                if {[dict exists $names [lindex $f 1]]} {
                    dict lappend symm_recs [lindex $f 2] \
                        [list [dict get $names [lindex $f 1]] [lindex $f 3] [lindex $f 4] [lindex $f 5]]
                }
            }
        }
    }
    set ::incr_hilight $incr_save
    set summary [concat $summary [sfp_apply_symmetry $symm_recs]]
    xschem redraw
    if {$quiet} {
        return {1 {}}
    } elseif {[llength $summary] == 0} {
        sfp_show_message "Detect primitives" "No known topology found."
    } else {
        sfp_show_message "Detect primitives" \
            "[join $summary \n]\n\nTags are in each instance's topo= property; a saved\
            topology's symmetry in symm=. Arjita > Detect primitives again
            (Ctrl+Shift+D) clears both."
    }
    return {1 {}}
}

# A pattern's symmetry for each group it found ({group {{inst axis dir label}
# ...}}): symm=<dir><n>:<label> on its devices, n a new axis number per
# (group, axis) above every one in use, marked symm_auto=1 for re-detection
# and the clearing to replace or clear. A group with a device that already
# has a symm= of the user's is left alone; of groups sharing devices, the
# larger one (it covers more of the circuit) gets them. Returns summary lines.
proc sfp_apply_symmetry {recs} {
    if {[dict size $recs] == 0} { return {} }
    set top 0
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        if {[regexp {^[VH](\d+):} [xschem getprop instance [lindex $line 0] symm] -> n] && $n > $top} {
            set top $n
        }
    }
    set out {}
    set order {}
    dict for {group devs} $recs { lappend order [list $group [llength $devs]] }
    set taken [dict create]                        ;# instance -> the group whose symmetry it got
    foreach item [lsort -integer -decreasing -index 1 $order] {    ;# merge sort: ties keep detection order
        set group [lindex $item 0]
        set devs [dict get $recs $group]
        set own {}
        set by {}
        foreach d $devs {
            set inst [lindex $d 0]
            if {[dict exists $taken $inst]} {
                lappend by [dict get $taken $inst]
            } elseif {[xschem getprop instance $inst symm] ne ""} {
                lappend own $inst
            }
        }
        if {[llength $own] > 0} {
            lappend out "$group  symmetry not applied: [join $own {, }] already has your own symm="
            continue
        }
        if {[llength $by] > 0} {
            lappend out "$group  symmetry not applied: its devices are in [join [lsort -unique $by] {, }]'s"
            continue
        }
        set axis_num [dict create]
        set axes {}
        foreach d $devs {
            lassign $d inst k dir label
            if {![dict exists $axis_num $k]} {
                dict set axis_num $k [incr top]
                lappend axes "$dir$top"
            }
            xschem setprop -fast instance $inst symm "$dir[dict get $axis_num $k]:$label"
            xschem setprop -fast instance $inst symm_auto 1
            dict set taken $inst $group
        }
        lappend out "$group  symmetric about [join $axes {, }] (symm=)"
    }
    return $out
}

# --- Save schematic as topology ------------------------------------------
# A schematic drawn AS a topology (a template: say two matched pfets on one
# gate and a diode) becomes a pattern for Detect primitives: its devices the
# roles, its nets variables (topology.py pattern_from_netlist). The entry goes
# into topologies.yaml beside the schematic -- Detect primitives reads that
# for every schematic in the folder -- replacing one with the same tag.
proc sfp_ask {prompt preset} {
    return [input_line $prompt {} $preset 16]
}

proc sfp_save_topology {} {
    global sfp_python sfp_circuits_dir
    set sch [xschem get schname]
    if {$sch eq ""} {
        sfp_show_message "sfp: error" "No schematic is currently open."
        return
    }
    set netlist_path [sfp_lvs_netlist $sch [sfp_work_dir $sch]]
    if {$netlist_path eq ""} { return }
    sfp_write_symm_json $netlist_path              ;# the template's symm=, kept by role
    set stem [file rootname [file tail $sch]]
    regsub -all {[^A-Z0-9]} [string toupper $stem] {} preset
    set tag [string trim [sfp_ask "Topology tag (instances get <tag><n>:<role>):" $preset]]
    if {$tag eq ""} { return }
    set out [file join [file dirname $sch] topologies.yaml]
    set script [file join $sfp_circuits_dir topology.py]
    if {[catch {exec $sfp_python $script --save-pattern $tag --name $stem --out $out \
                    $netlist_path 2>@1} msg]} {
        sfp_show_message "sfp: save as topology failed" $msg
        return
    }
    sfp_show_message "Save as topology" "$msg\n\nDetect primitives now finds it in every\
        schematic of this folder; copy the entry into ~/.config/sfp/topologies.yaml\
        to use it everywhere."
}

# Same create-or-get "Arjita" menu as symm_shortcut.tcl (whichever is
# sourced first defines it).
if {[info procs arjita_menu] eq ""} {
    proc arjita_menu {} {
        set topwin [xschem get top_path]
        set m $topwin.menubar.arjita
        if {![winfo exists $m]} {
            $topwin.menubar insert Netlist cascade -label Arjita -menu $m
            menu $m -tearoff 0
        }
        return $m
    }
}

# The Arjita menu, in four groups: placing; what the schematic asks of the
# layout; saving it as a topology; the .arjita bundle (arjita_bundle.tcl's
# add_arjita_bundle_menu, below). Built from empty: symm_shortcut.tcl,
# sourced first, has put its two entries there, and they belong in the
# second group (add_symm_menu adds them again, here).
# Not in the menu for now: Circuit class (add_arjita_classes_menu) and
# Define Bus... (add_arjita_bus_menu). Their procs are all still here.
proc add_sfp_menu {} {
    set m [arjita_menu]
    $m delete 0 end
    $m configure -postcommand sfp_primitives_sync
    $m add command -label "Place & Legalize..." \
        -accelerator "Ctrl+Shift+P" -command { sfp_place_menu }
    $m add separator
    if {[info procs add_symm_menu] ne ""} { add_symm_menu }
    $m add checkbutton -label "Detect primitives" -variable sfp_primitives_on \
        -accelerator "Ctrl+Shift+D" -command { sfp_toggle_primitives }
    $m add command -label "Interleave selection as group..." \
        -accelerator "Ctrl+Shift+I" -command { sfp_interleave_selection }
    $m add separator
    $m add command -label "Save schematic as topology..." -command { sfp_save_topology }
}

add_sfp_menu
add_arjita_bundle_menu
bind [xschem get current_win_path] <Control-Shift-P> { sfp_place_menu }
bind [xschem get current_win_path] <Control-Shift-D> { sfp_toggle_primitives }
bind [xschem get current_win_path] <Control-Shift-I> { sfp_interleave_selection }

# --- the link to KLayout (arjita_link.tcl) ---------------------------------
# Every 2 s: a heartbeat in the mailbox of each open schematic's work
# directory (so a KLayout linked to any of them finds this xschem), and the
# messages KLayout left there.
proc sfp_open_schematics {} {
    set out {}
    if {[catch {xschem tab_list} tabs]} {
        set tabs [list "" [xschem get schname]]
    }
    foreach {win file} $tabs {
        if {$file ne "" && [file extension $file] eq ".sch"} {
            lappend out $win [file normalize $file]
        }
    }
    return $out
}

proc sfp_open_schematic {sch} {
    set sch [file normalize $sch]
    set found 0
    foreach {win file} [sfp_open_schematics] {
        if {$file eq $sch} {
            xschem new_schematic switch $win
            set found 1
            break
        }
    }
    if {!$found} { xschem load_new_window $sch }
    catch { wm deiconify . }
    catch { raise . }
}

# KLayout applied an incremental placement: tell the user what changed.
proc sfp_eco_done {d} {
    foreach k {kept resized added removed moved ripped hand_removed pwr_grid note} {
        set v($k) [expr {[dict exists $d $k] ? [dict get $d $k] : ""}]
    }
    foreach k {kept resized added removed moved hand_removed} {
        if {$v($k) eq ""} { set v($k) 0 }
    }
    set lines [list "kept $v(kept), resized $v(resized), added $v(added), removed $v(removed), moved $v(moved)"]
    if {$v(ripped) ne ""} { lappend lines "re-route: [string map {, {, }} $v(ripped)]" }
    if {$v(hand_removed) ne "0"} { lappend lines "hand-drawn wires removed: $v(hand_removed)" }
    if {$v(pwr_grid) eq "1"} { lappend lines "power-grid straps were ripped up: re-run the grid" }
    if {$v(note) ne ""} { lappend lines $v(note) }
    set summary [join $lines "\n"]
    puts "sfp: ECO [join $lines {; }]"
    sfp_show_message "sfp: layout updated" $summary
}

# The tick never creates folders: a tab is served only once its work
# directory exists (Place creates it, or KLayout's link does). Each tab has
# its own catch; an error is logged once per schematic until its text changes.
# A message older than $arjita_xschem_msg_max_age_s is dropped unread.
proc arjita_xschem_tick {} {
    global arjita_tick_err arjita_xschem_msg_max_age_s
    foreach {win sch} [sfp_open_schematics] {
        set msg ""
        if {[catch {
            set wd [sfp_work_dir_path $sch]
            if {[file isdirectory $wd]} {
                arjita_beat $wd xschem [dict create schematic $sch]
                foreach m [arjita_receive $wd xschem] {
                    lassign $m path d
                    arjita_done $path
                    set sent [arjita_message_time $path]
                    if {$sent ne "" && [arjita_now] - $sent > $arjita_xschem_msg_max_age_s} { continue }
                    switch -- [dict get $d type] {
                        open_schematic {
                            if {[dict exists $d schematic]} { sfp_open_schematic [dict get $d schematic] }
                        }
                        eco_done { sfp_eco_done $d }
                        layout_linked {
                            puts "sfp: KLayout linked [dict get $d layout_file] to [dict get $d schematic]"
                        }
                    }
                }
            }
        } msg]} {
            if {![info exists arjita_tick_err($sch)] || $arjita_tick_err($sch) ne $msg} {
                set arjita_tick_err($sch) $msg
                puts "sfp: link tick ($sch): $msg"
            }
        } else {
            unset -nocomplain arjita_tick_err($sch)
        }
    }
    after 2000 arjita_xschem_tick
}
after cancel arjita_xschem_tick
after 2000 arjita_xschem_tick

# --- auto-trigger on save ------------------------------------------------
# xschem exposes no post-save hook, so this wraps the `xschem` Tcl command
# itself via `rename`. File>Save and the toolbar floppy button both run the
# Tcl command `xschem save` (xschem.tcl: `-command "xschem save"`), so the
# {save saveas} check below catches them. Ctrl+S does NOT: callback.c
# handles it in C and calls save() directly, never `xschem save`. What
# does reach Tcl is the key event itself -- every keypress on a drawing
# window is bound to `xschem callback %W %T %x %y %N 0 0 %s`, which also
# passes through this wrapper -- so a Ctrl+S KeyPress is recognised there
# and placement follows once xschem's own save has run.
# Off by default: a save only saves. The box in the Place & Legalize dialog
# turns it on for the session; `set sfp_auto_place_on_save 1` in xschemrc,
# for good.
if {![info exists sfp_auto_place_on_save]} { set sfp_auto_place_on_save 0 }

# 1 if `xschem callback ...` args are a Ctrl+S KeyPress: %T == 2 (KeyPress),
# %N == 115 (keysym "s"), and of %s's Shift(1)/Control(4)/Alt(8) bits only
# Control is set -- Ctrl+Shift+S is Save As, which already goes through
# `xschem saveas`, and Ctrl+Alt+S is save-as-symbol.
proc sfp_is_ctrl_s {argv} {
    if {[llength $argv] < 9 || [lindex $argv 0] ne "callback"} { return 0 }
    lassign [lrange $argv 2 8] type x y keysym b1 b2 state
    foreach v [list $type $keysym $state] {
        if {![string is integer -strict $v]} { return 0 }
    }
    return [expr {$type == 2 && $keysym == 115 && ($state & 13) == 4}]
}

if {[info commands ::xschem_orig] eq ""} {
    rename ::xschem ::xschem_orig
}
# Defined outside the rename guard so re-sourcing this file in a running
# xschem picks up a changed wrapper instead of silently keeping the old one.
proc ::xschem {args} {
    global sfp_auto_place_on_save
    set ctrl_s [sfp_is_ctrl_s $args]
    set result [uplevel 1 [linsert $args 0 ::xschem_orig]]
    if {$sfp_auto_place_on_save} {
        if {[llength $args] > 0 && [lindex $args 0] in {save saveas}} {
            catch { sfp_place_current_schematic save }
        } elseif {$ctrl_s && ![::xschem_orig get modified]} {
            # Not modified afterwards == the C save() actually wrote the
            # file; skips a cancelled Save-As (untitled schematic) and a
            # failed write.
            catch { sfp_place_current_schematic save }
        }
    }
    return $result
}
