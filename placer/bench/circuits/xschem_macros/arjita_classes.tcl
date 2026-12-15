### Arjita > Circuit class: the schematic's class (class= in its K {} block, xschem's
### schematic property string), Suggest class..., Class settings... and Apply class setup.
### Sourced by sfp_place.tcl. Every class, field, guess and check comes from the circuit-class
### command line (bench.circuits.circuit_classes, docs/circuit_classes_cli.md); this file only
### shows what it prints and applies what the designer accepts.
###
### The live schematic, not the file on disk: the class radiobuttons read class= from
### `xschem get schsymbolprop`, and the commands that read a .sch (get, effective) are given a
### snapshot -- the saved file with its K {} block replaced by the live one, at
### <work dir>/class/<stem>.sch -- so a class set a moment ago counts before it is saved.
### `xschem set schsymbolprop` does not mark the schematic modified: every write is followed by
### `xschem set_modify 1`.

# --- the command line ----------------------------------------------------------------------

# stdout of `python3 -m bench.circuits.circuit_classes <args>`, run in the placer directory (so
# `bench` imports; every path argument must be absolute). stderr goes to a file: exec would take
# any stderr line for a failure. On failure, the error is the CLI's `ERROR` line.
proc arjita_class_text {args} {
    global sfp_python sfp_root
    set errf [file tempfile errpath]
    close $errf
    set here [pwd]
    try {
        cd $sfp_root
        set failed [catch {exec $sfp_python -m bench.circuits.circuit_classes {*}$args 2> $errpath} out]
    } finally {
        cd $here
    }
    set fh [open $errpath r]
    set err [string trim [read $fh]]
    close $fh
    file delete -force $errpath
    if {$failed} {
        foreach line [split $out "\n"] {
            if {[string match "ERROR\t*" $line]} { return -code error [string range $line 6 end] }
        }
        set msg [string trim [regsub {\s*child process exited abnormally\s*$} $out ""]]
        return -code error [string trim "$msg\n$err"]
    }
    return $out
}

# The command's output lines, each split into its tab-separated fields.
proc arjita_class_rows {args} {
    set rows {}
    foreach line [split [arjita_class_text {*}$args] "\n"] {
        if {$line ne ""} { lappend rows [split $line "\t"] }
    }
    return $rows
}

# {{name title} ...} of every class, in menu order (from `model` rows)
proc arjita_class_list {model} {
    set out {}
    foreach r $model {
        if {[lindex $r 0] eq "class"} { lappend out [lrange $r 1 2] }
    }
    return $out
}

proc arjita_class_names {} {
    set out {}
    foreach c [arjita_class_list [arjita_class_rows model]] { lappend out [lindex $c 0] }
    return $out
}

# --- the K {} block --------------------------------------------------------------------------
# Read and edited by the CLI's `kblock` (the placer's own tokenizer, circuit_classes.set_k_props'
# rules): the live block text goes through a temp file as it is.

proc arjita_kblock_tmp {block} {
    set fh [file tempfile path arjita_kblock.txt]
    fconfigure $fh -translation binary
    puts -nonewline $fh [encoding convertto utf-8 $block]
    close $fh
    return $path
}

# {props {key value ...} junk {word ...}} of the block text
proc arjita_kblock_read {block} {
    set f [arjita_kblock_tmp $block]
    try {
        set rows [arjita_class_rows kblock $f]
    } finally {
        file delete -force $f
    }
    set props {}
    set junk {}
    foreach r $rows {
        switch -- [lindex $r 0] {
            prop { dict set props [lindex $r 1] [lindex $r 2] }
            junk { lappend junk [lindex $r 1] }
        }
    }
    return [dict create props $props junk $junk]
}

# The block with `sets` ({key value ...}, values not empty) set and the keys in `unsets`
# removed, as the CLI edits it: the other tokens and the text between them stay as they are. A
# block with text that is no key=value, or a value it cannot hold, is an error (the CLI's).
proc arjita_kblock_edit {block sets {unsets {}}} {
    set edits {}
    dict for {k v} $sets { lappend edits "$k=$v" }
    foreach k $unsets { lappend edits "$k=" }
    if {![llength $edits]} { return $block }
    set f [arjita_kblock_tmp $block]
    try {
        arjita_class_rows kblock $f {*}$edits
        set fh [open $f r]
        fconfigure $fh -translation binary
        set out [encoding convertfrom utf-8 [read $fh]]
        close $fh
    } finally {
        file delete -force $f
    }
    return $out
}

# the block as xschem saves it inside K {...}
proc arjita_kblock_escape {s} {
    return [string map [list \\ \\\\ \{ \\\{ \} \\\}] $s]
}

# {first after-last} of the text inside a saved schematic's K {...}, or {} when it has none
proc arjita_kblock_span {text} {
    if {![regexp -indices -lineanchor {^K \{} $text m]} { return {} }
    set i [expr {[lindex $m 1] + 1}]
    set first $i
    set depth 1
    set n [string length $text]
    while {$depth && $i < $n} {
        set c [string index $text $i]
        if {$c eq "\\"} {
            incr i
        } elseif {$c eq "\{"} {
            incr depth
        } elseif {$c eq "\}"} {
            incr depth -1
        }
        incr i
    }
    return [list $first [expr {$depth == 0 ? $i - 1 : $i}]]
}

# The snapshot the CLI reads for `sch`: the saved file with the live K {} block (see the top).
proc arjita_class_snapshot {sch} {
    set k [arjita_kblock_escape [xschem get schsymbolprop]]
    set text "v {xschem version=3.4.8 file_version=1.2}\n"
    if {[file readable $sch]} {
        set fh [open $sch r]
        fconfigure $fh -encoding utf-8
        set text [read $fh]
        close $fh
    }
    set span [arjita_kblock_span $text]
    if {[llength $span]} {
        set text "[string range $text 0 [lindex $span 0]-1]$k[string range $text [lindex $span 1] end]"
    } else {
        set nl [string first "\n" $text]
        set text "[string range $text 0 $nl]K {$k}\n[string range $text $nl+1 end]"
    }
    set dir [file join [sfp_work_dir $sch] class]
    file mkdir $dir
    set snap [file join $dir [file tail $sch]]
    set fh [open $snap w]
    fconfigure $fh -encoding utf-8
    puts -nonewline $fh $text
    close $fh
    return $snap
}

# --- the class -----------------------------------------------------------------------------------

# the open schematic's class= (live, read by the CLI), generic when it has none
proc arjita_class_get {} {
    set p [dict get [arjita_kblock_read [xschem get schsymbolprop]] props]
    set c [expr {[dict exists $p class] ? [dict get $p class] : ""}]
    return [expr {$c eq "" ? "generic" : $c}]
}

# the radiobuttons' variable, from the live class ("" when it cannot be read)
proc arjita_class_refresh {} {
    if {[catch {arjita_class_get} c]} { set c "" }
    set ::arjita_class $c
}

# {class traits warning} as the CLI reads the live block (an unknown class reads as generic,
# with a warning)
proc arjita_class_check {sch} {
    set out [dict create class generic traits {} warning ""]
    foreach r [arjita_class_rows get [arjita_class_snapshot $sch]] {
        switch -- [lindex $r 0] {
            class { dict set out class [lindex $r 1]; dict set out traits [split [lindex $r 2] ,] }
            warning { dict set out warning [string trim "[dict get $out warning]\n[lindex $r 1]"] }
        }
    }
    return $out
}

# class= of the open schematic, set to `name` (one of the CLI's classes; generic removes it)
proc arjita_class_set {name} {
    if {[catch {arjita_class_names} names]} {
        sfp_show_message "Circuit class" "The classes could not be read:\n$names"
        return 0
    }
    if {$name ni $names} {
        sfp_show_message "Circuit class" "unknown class '$name'; the classes are [join $names {, }]."
        arjita_class_refresh
        return 0
    }
    set block [xschem get schsymbolprop]
    if {$name eq "generic"} {
        set err [catch {arjita_kblock_edit $block {} class} new]
    } else {
        set err [catch {arjita_kblock_edit $block [list class $name]} new]
    }
    if {$err} {
        sfp_show_message "Circuit class" "The class was not set: $new"
        arjita_class_refresh
        return 0
    }
    set ::arjita_class $name
    if {$new ne $block} {
        xschem set schsymbolprop $new
        xschem set_modify 1
    }
    return 1
}

# the open schematic (normalized), or "" after saying there is none
proc arjita_class_schematic {title} {
    set sch [xschem get schname]
    if {$sch eq ""} {
        sfp_show_message $title "No schematic is currently open."
        return ""
    }
    return [file normalize $sch]
}

# The schematic's class for a dialog, or "" after showing why there is none to use: the CLI's
# warning when the live class is unknown. A warning about a trait only is logged.
proc arjita_class_known {title sch} {
    if {[catch {arjita_class_check $sch} c]} {
        sfp_show_message $title "The class could not be read:\n$c"
        return ""
    }
    if {[dict get $c warning] ne ""} {
        if {[catch {arjita_class_get} live] || [dict get $c class] ne $live} {
            sfp_show_message $title "[dict get $c warning]\n\nChoose a class in Arjita > Circuit class first."
            return ""
        }
        puts "sfp: [dict get $c warning]"
    }
    return [dict get $c class]
}

# --- the menu ------------------------------------------------------------------------------------

# Arjita > Circuit class, filled each time it opens: the CLI's classes (user class files
# included) and the open schematic's class ticked.
proc arjita_classes_fill {m} {
    global arjita_class
    $m delete 0 end
    if {[catch {arjita_class_list [arjita_class_rows model]} classes]} {
        $m add command -label "Classes unavailable: $classes" -state disabled
        return
    }
    set names {}
    foreach c $classes { lappend names [lindex $c 0] }
    if {[catch {arjita_class_get} arjita_class]} {
        $m add command -label "The class cannot be read: $arjita_class" -state disabled
        set arjita_class ""
    } elseif {$arjita_class ni $names} {
        $m add command -label "Unknown class '$arjita_class' (placed as generic)" -state disabled
    }
    foreach c $classes {
        lassign $c name title
        $m add radiobutton -label $title -variable arjita_class -value $name \
            -command [list arjita_class_set $name]
    }
    $m add separator
    $m add command -label "Suggest class..." -command arjita_class_suggest
    $m add command -label "Class settings..." -command arjita_class_settings
    $m add command -label "Apply class setup" -command arjita_class_apply_setup
}

proc add_arjita_classes_menu {} {
    set m [arjita_menu]
    set sub $m.classes
    $m add separator
    $m add cascade -label "Circuit class" -menu $sub
    if {![winfo exists $sub]} {
        menu $sub -tearoff 0 -postcommand [list arjita_classes_fill $sub]
    }
}

# --- dialogs: shared -----------------------------------------------------------------------------
# Each dialog is modal and returns {ok value}; the procs that call them hold the logic.

proc arjita_dialog_close {w result} {
    set ::arjita_dialog_result $result
    destroy $w
}

proc arjita_dialog_open {w title} {
    catch {destroy $w}
    toplevel $w
    wm title $w $title
    set ::arjita_dialog_result {0 {}}
    wm protocol $w WM_DELETE_WINDOW [list arjita_dialog_close $w {0 {}}]
}

proc arjita_dialog_wait {w} {
    catch {grab $w}
    tkwait window $w
    return $::arjita_dialog_result
}

# a read-only text box showing `lines`
proc arjita_dialog_text {t lines} {
    $t configure -state normal
    $t delete 1.0 end
    $t insert end [join $lines "\n"]
    $t configure -state disabled
}

# --- Suggest class... ----------------------------------------------------------------------------

proc arjita_suggest_dialog {rows} {
    set w .arjita_suggest
    arjita_dialog_open $w "Suggest class"
    label $w.head -text "Classes for this schematic, best first:" -anchor w
    pack $w.head -fill x -padx 10 -pady {10 4}
    set i 0
    foreach r $rows {
        lassign $r cls title score reasons
        set f $w.r[incr i]
        frame $f -relief groove -borderwidth 1
        label $f.t -text "$title  (score $score)" -anchor w
        button $f.use -text "Use $cls" -command [list arjita_dialog_close $w [list 1 $cls]]
        message $f.m -text $reasons -width 460
        grid $f.t $f.use -padx 6 -pady 2
        grid $f.m - -padx 6 -pady {0 4} -sticky w
        grid $f.t -sticky w
        grid $f.use -sticky e
        grid columnconfigure $f 0 -weight 1
        pack $f -fill x -padx 10 -pady 3
    }
    button $w.cancel -text Cancel -command [list arjita_dialog_close $w {0 {}}]
    pack $w.cancel -pady 10
    return [arjita_dialog_wait $w]
}

proc arjita_class_suggest {} {
    set title "Suggest class"
    set sch [arjita_class_schematic $title]
    if {$sch eq ""} { return }
    set sp [sfp_lvs_netlist $sch [sfp_work_dir $sch]]
    if {$sp eq ""} { return }
    if {[catch {
        set titles [dict create]
        foreach c [arjita_class_list [arjita_class_rows model]] { dict set titles {*}$c }
        set rows {}
        foreach r [arjita_class_rows suggest $sp] {
            if {[lindex $r 0] ne "suggest"} { continue }
            lassign $r - cls score reasons
            set t [expr {[dict exists $titles $cls] ? [dict get $titles $cls] : $cls}]
            lappend rows [list $cls $t $score $reasons]
        }
    } err]} {
        sfp_show_message $title "Suggest class failed:\n$err"
        return
    }
    lassign [arjita_suggest_dialog $rows] ok cls
    if {$ok} { arjita_class_set $cls }
}

# --- Class settings... ---------------------------------------------------------------------------

proc arjita_class_settings {} {
    set title "Class settings"
    set sch [arjita_class_schematic $title]
    if {$sch eq ""} { return }
    set cls [arjita_class_known $title $sch]
    if {$cls eq ""} { return }
    # the DAC's settings span its sub-cells (dac-setup / dac-write); any other class's are the
    # open cell's own keys
    if {$cls eq "dac"} {
        arjita_dac_settings $sch
    } else {
        arjita_cell_settings $sch $cls
    }
}

# the floorplan.json hier_place reads for the cell: <stem>.floorplan.json, else floorplan.json
proc arjita_floorplan_file {sch} {
    set dir [file dirname $sch]
    set own [file join $dir "[file rootname [file tail $sch]].floorplan.json"]
    return [expr {[file isfile $own] ? $own : [file join $dir floorplan.json]}]
}

# --- a class's cell keys (not the DAC) ---

# a key set in floorplan.json or by the labels' shield=: shown, not edited here
proc arjita_cell_fixed {src} {
    return [expr {$src in {floorplan.json label}}]
}

# {sets unsets} for the edited `values` ({key value ...}) of `rows` ({key value source}): a
# changed value is set in K {}; one emptied is removed from it. Keys from floorplan.json or the
# labels are left out (arjita_cell_fixed).
proc arjita_cell_edits {rows values} {
    set sets {}
    set unsets {}
    foreach r $rows {
        lassign $r k v src
        set new [dict get $values $k]
        if {$new eq $v || [arjita_cell_fixed $src]} { continue }
        if {$new ne ""} {
            dict set sets $k $new
        } elseif {$src eq "K"} {
            lappend unsets $k
        }
    }
    return [list $sets $unsets]
}

# the changes OK would make, one "key: old -> new" each
proc arjita_cell_changes {rows values} {
    lassign [arjita_cell_edits $rows $values] sets unsets
    set out {}
    foreach r $rows {
        lassign $r k v
        set old [expr {$v eq "" ? "(unset)" : $v}]
        if {[dict exists $sets $k]} {
            lappend out "$k: $old -> [dict get $sets $k]"
        } elseif {$k in $unsets} {
            lappend out "$k: $old -> (removed)"
        }
    }
    return $out
}

proc arjita_cell_dialog {cls rows block} {
    set w .arjita_cell
    arjita_dialog_open $w "Class settings: $cls"
    unset -nocomplain ::arjita_cell_val
    set ::arjita_cell_rows $rows
    set ::arjita_cell_block $block
    label $w.head -justify left -anchor w -wraplength 640 -text "This cell's keys for the $cls class. OK writes the changes\
        listed below into its properties (K {}); an emptied value is removed from them. A key set in\
        floorplan.json or by a label's shield= is shown, not changed here: edit it there."
    pack $w.head -fill x -padx 10 -pady {10 6}
    set f $w.keys
    frame $f
    grid [label $f.h0 -text Key -anchor w] [label $f.h1 -text Value -anchor w] [label $f.h2 -text From -anchor w] -sticky w -padx 4
    set i 0
    foreach r $rows {
        lassign $r k v src
        set ::arjita_cell_val($k) $v
        incr i
        set fixed [arjita_cell_fixed $src]
        grid [label $f.k$i -text $k -anchor w] \
            [entry $f.e$i -width 36 -textvariable ::arjita_cell_val($k) -state [expr {$fixed ? "readonly" : "normal"}]] \
            [label $f.s$i -text [expr {$fixed ? "$src (not changed here)" : $src}] -anchor w] -sticky w -padx 4 -pady 1
    }
    pack $f -padx 10
    label $w.changes -justify left -anchor w
    pack $w.changes -fill x -padx 10 -pady 4
    label $w.problems -foreground red3 -justify left -anchor w -wraplength 640
    pack $w.problems -fill x -padx 10 -pady 4
    frame $w.b
    button $w.b.ok -text OK -width 8 -command [list arjita_cell_dialog_ok $w]
    button $w.b.cancel -text Cancel -width 8 -command [list arjita_dialog_close $w {0 {}}]
    pack $w.b.ok $w.b.cancel -side left -padx 6
    pack $w.b -pady 8
    trace add variable ::arjita_cell_val write [list arjita_cell_dialog_edited $w]
    arjita_cell_dialog_check $w
    return [arjita_dialog_wait $w]
}

proc arjita_cell_dialog_values {} {
    set values {}
    foreach r $::arjita_cell_rows {
        set k [lindex $r 0]
        dict set values $k $::arjita_cell_val($k)
    }
    return $values
}

# an edit: the change list now, the CLI's check of the values a moment later (OK waits for it)
proc arjita_cell_dialog_edited {w args} {
    if {![winfo exists $w]} { return }
    $w.b.ok configure -state disabled
    after cancel arjita_cell_dialog_check $w
    after 300 [list arjita_cell_dialog_check $w]
}

# the changes OK would make; OK is off while the CLI refuses one of the values
proc arjita_cell_dialog_check {w} {
    if {![winfo exists $w]} { return }
    set values [arjita_cell_dialog_values]
    set changes [arjita_cell_changes $::arjita_cell_rows $values]
    $w.changes configure -text [expr {[llength $changes] ? "OK would set:\n  [join $changes "\n  "]" : "No changes."}]
    lassign [arjita_cell_edits $::arjita_cell_rows $values] sets unsets
    set err [catch {arjita_kblock_edit $::arjita_cell_block $sets $unsets} msg]
    $w.problems configure -text [expr {$err ? $msg : ""}]
    $w.b.ok configure -state [expr {$err ? "disabled" : "normal"}]
}

proc arjita_cell_dialog_ok {w} {
    set values [arjita_cell_dialog_values]
    unset -nocomplain ::arjita_cell_val
    arjita_dialog_close $w [list 1 $values]
}

proc arjita_cell_settings {sch cls} {
    set title "Class settings"
    if {[catch {
        set model [arjita_class_rows model]
        set keys {}
        foreach r $model {
            if {[lindex $r 0] eq "field" && [lindex $r 1] eq $cls && [lindex $r 3] eq "cell"} {
                lappend keys [lindex $r 2]
            }
        }
        if {[llength $keys]} {
            set args [list effective [arjita_class_snapshot $sch]]
            set fp [arjita_floorplan_file $sch]
            if {[file isfile $fp]} { lappend args $fp }
            set eff [dict create]
            foreach r [arjita_class_rows {*}$args] {
                if {[lindex $r 0] eq "key"} { dict set eff [lindex $r 1] [lrange $r 2 3] }
            }
        }
    } err]} {
        sfp_show_message $title "The class settings could not be read:\n$err"
        return
    }
    set ctitle $cls
    foreach c [arjita_class_list $model] {
        if {[lindex $c 0] eq $cls} { set ctitle [lindex $c 1] }
    }
    if {![llength $keys]} {
        sfp_show_message $title "The $ctitle class has no settings of its own for this cell: its properties go\
            on the devices and net labels (Arjita > Circuit class > Apply class setup)."
        return
    }
    set block [xschem get schsymbolprop]
    if {[catch {dict get [arjita_kblock_read $block] props} own]} {
        sfp_show_message $title "The schematic's properties could not be read:\n$own"
        return
    }
    set rows {}
    foreach k $keys {
        if {[dict exists $eff $k]} {
            lappend rows [list $k {*}[dict get $eff $k]]
        } elseif {[dict exists $own $k]} {
            lappend rows [list $k [dict get $own $k] K]
        } else {
            lappend rows [list $k "" default]
        }
    }
    lassign [arjita_cell_dialog $ctitle $rows $block] ok values
    if {!$ok} { return }
    lassign [arjita_cell_edits $rows $values] sets unsets
    if {![dict size $sets] && ![llength $unsets]} { return }
    if {[catch {arjita_kblock_edit $block $sets $unsets} new]} {
        sfp_show_message $title "Nothing was written: $new"
        return
    }
    xschem set schsymbolprop $new
    xschem set_modify 1
}

# --- the DAC: its sub-cells' roles and keys, the array's nets --------------------------------------

# dac-setup --json's object as the dialog edits it: cells {cell {role r keys {k v}}}, grid,
# trunk, shield_candidates, notes, and the ticked shields (none at first)
proc arjita_dac_state {setup} {
    set st [dict create cells {} grid {} trunk {} shield_candidates {} notes {} shields {}]
    foreach k [dict keys $st] {
        if {[dict exists $setup $k]} { dict set st $k [dict get $setup $k] }
    }
    return $st
}

proc arjita_json_quote {s} {
    return "\"[string map [list \\ \\\\ \" \\\" \n \\n \r \\r \t \\t \b \\b \f \\f] $s]\""
}

proc arjita_json_strings {l} {
    set q {}
    foreach x $l { lappend q [arjita_json_quote $x] }
    return "\[[join $q {, }]\]"
}

# the file dac-write and preview dac take: cells, grid, trunk and shields
proc arjita_dac_json {st} {
    set cells {}
    dict for {c v} [dict get $st cells] {
        set keys {}
        dict for {k x} [dict get $v keys] { lappend keys "[arjita_json_quote $k]: [arjita_json_quote $x]" }
        lappend cells "    [arjita_json_quote $c]: \{\"role\": [arjita_json_quote [dict get $v role]],\
            \"keys\": \{[join $keys {, }]\}\}"
    }
    set out "\{\n  \"cells\": \{\n[join $cells ",\n"]\n  \},\n"
    foreach k {grid trunk shields} {
        append out "  \"$k\": [arjita_json_strings [dict get $st $k]][expr {$k eq "shields" ? "" : ","}]\n"
    }
    return "$out\}\n"
}

proc arjita_dac_write_json {sch st} {
    set path [file join [sfp_work_dir $sch] "[file rootname [file tail $sch]].dac_setup.json"]
    set fh [open $path w]
    fconfigure $fh -encoding utf-8
    puts -nonewline $fh [arjita_dac_json $st]
    close $fh
    return $path
}

# {changes problems} of the edited setup: changes {cell key value ...} as triples
proc arjita_dac_check {sch sp dir st} {
    set changes {}
    set problems {}
    foreach r [arjita_class_rows preview dac [arjita_dac_write_json $sch $st] $sp $dir] {
        switch -- [lindex $r 0] {
            change { lappend changes [lrange $r 1 3] }
            problem { lappend problems [lindex $r 1] }
        }
    }
    return [dict create changes $changes problems $problems]
}

# Write the sub-cells (dac-write, all or nothing; the other open schematics are passed so it
# refuses to write one of them) and set the top's keys on the open schematic -- but not a key
# its live properties already set (an unsaved value of the designer's is never overwritten).
# Returns what was done; an error (nothing written) is the CLI's message, or this schematic's
# properties not being readable (checked first, so the top's keys can be set afterwards).
proc arjita_dac_write {sch dir st} {
    set live [arjita_kblock_read [xschem get schsymbolprop]]
    if {[llength [dict get $live junk]]} {
        error "this schematic's properties cannot be read at '[lindex [dict get $live junk] 0]'\
            (Edit > Edit schematic properties): its keys could not be set"
    }
    set open {}
    foreach {win file} [sfp_open_schematics] {
        if {$file ne $sch} { lappend open $file }
    }
    set args [list dac-write [arjita_dac_write_json $sch $st] $dir]
    if {[llength $open]} { lappend args [join $open :] }
    set top {}
    set wrote {}
    foreach r [arjita_class_rows {*}$args] {
        switch -- [lindex $r 0] {
            top { set top [dict get [arjita_kblock_read [lindex $r 1]] props] }
            wrote { dict set wrote [lindex $r 1] [split [lindex $r 2] ,] }
        }
    }
    set lines {}
    dict for {c keys} $wrote { lappend lines "  $c: [join $keys {, }]" }
    set out [expr {[llength $lines] ? "Written (each file keeps a .bak):\n[join $lines \n]" : "No sub-cell needed a change."}]
    set own [dict get $live props]
    set kept {}
    dict for {k v} $top {
        if {[dict exists $own $k]} {
            lappend kept "$k=[dict get $own $k]"
            dict unset top $k
        }
    }
    if {[dict size $top]} {
        set block [xschem get schsymbolprop]
        if {[catch {arjita_kblock_edit $block $top} new]} {
            append out "\n\nThis schematic's keys were not set: $new"
        } else {
            xschem set schsymbolprop $new
            xschem set_modify 1
            set kv {}
            dict for {k v} $top { lappend kv "$k=$v" }
            append out "\n\nSet on this schematic (save it to keep them): [join $kv { }]"
        }
    }
    if {[llength $kept]} {
        append out "\n\nKept on this schematic (already set there): [join $kept { }]"
    }
    # a ticked shield is written as the array's route_shield only where nothing sets one yet
    # (its K {}, floorplan.json or its labels' shield=): say that the shields are kept from there
    set shields [dict get $st shields]
    if {[llength $shields]} {
        set kept {}
        dict for {c v} [dict get $st cells] {
            if {[dict get $v role] ne "array"} { continue }
            if {![dict exists $wrote $c] || "route_shield" ni [dict get $wrote $c]} { lappend kept $c }
        }
        if {[llength $kept]} {
            append out "\n\nShields [join $shields {, }] not written: [join $kept {, }] already sets route_shield\
                (its labels' shield= or its own settings), which is kept."
        }
    }
    return $out
}

proc arjita_dac_dialog {sch sp dir st} {
    set w .arjita_dac
    arjita_dialog_open $w "Class settings: DAC"
    unset -nocomplain ::arjita_dac_v
    set ::arjita_dac_st $st
    set ::arjita_dac_checked ""
    label $w.head -justify left -anchor w -wraplength 640 -text "The DAC's cells, their roles and keys, and the array's nets.\
        OK writes the sub-cells' schematics (each keeps a .bak) and sets this schematic's keys;\
        keys a cell already sets are left alone. Check shows what OK would change."
    pack $w.head -fill x -padx 10 -pady {10 6}
    set f $w.cells
    frame $f
    grid [label $f.h0 -text Cell -anchor w] [label $f.h1 -text Role -anchor w] \
        [label $f.h2 -text Key -anchor w] [label $f.h3 -text Value -anchor w] -sticky w -padx 4
    set i 0
    dict for {c v} [dict get $st cells] {
        set ::arjita_dac_v(role,$c) [dict get $v role]
        incr i
        set row [list [label $f.c$i -text $c -anchor w] [entry $f.r$i -width 8 -textvariable ::arjita_dac_v(role,$c)]]
        set first 1
        set j 0
        dict for {k x} [dict get $v keys] {
            set ::arjita_dac_v(key,$c,$k) $x
            incr j
            set kv [list [label $f.k${i}_$j -text $k -anchor w] \
                        [entry $f.v${i}_$j -width 40 -textvariable ::arjita_dac_v(key,$c,$k)]]
            if {$first} {
                grid {*}$row {*}$kv -sticky w -padx 4 -pady 1
                set first 0
            } else {
                grid x x {*}$kv -sticky w -padx 4 -pady 1
            }
        }
        if {$first} { grid {*}$row -sticky w -padx 4 -pady 1 }
    }
    pack $f -padx 10 -anchor w
    set n $w.nets
    frame $n
    set ::arjita_dac_v(grid) [join [dict get $st grid] ,]
    set ::arjita_dac_v(trunk) [join [dict get $st trunk] ,]
    grid [label $n.gl -text "Grid nets (array):" -anchor w] [entry $n.g -width 60 -textvariable ::arjita_dac_v(grid)] -sticky w -padx 4
    grid [label $n.tl -text "Trunk nets (array):" -anchor w] [entry $n.t -width 60 -textvariable ::arjita_dac_v(trunk)] -sticky w -padx 4
    set i 0
    foreach net [dict get $st shield_candidates] {
        set ::arjita_dac_v(shield,$net) [expr {$net in [dict get $st shields]}]
        grid [label $n.sl[incr i] -text [expr {$i == 1 ? "Shield (VSS beside it):" : ""}] -anchor w] \
            [checkbutton $n.s$i -text $net -variable ::arjita_dac_v(shield,$net) -anchor w] -sticky w -padx 4
    }
    pack $n -padx 10 -pady 6 -anchor w
    if {[llength [dict get $st notes]]} {
        message $w.notes -width 600 -text "Notes: [join [dict get $st notes] "\n"]"
        pack $w.notes -padx 10 -anchor w
    }
    text $w.out -width 90 -height 10 -wrap word -state disabled
    pack $w.out -padx 10 -pady 6 -fill both -expand 1
    frame $w.b
    button $w.b.check -text Check -width 8 -command [list arjita_dac_dialog_check $w $sch $sp $dir]
    button $w.b.ok -text OK -width 8 -state disabled -command [list arjita_dac_dialog_ok $w]
    button $w.b.cancel -text Cancel -width 8 -command [list arjita_dialog_close $w {0 {}}]
    pack $w.b.check $w.b.ok $w.b.cancel -side left -padx 6
    pack $w.b -pady 8
    arjita_dac_dialog_check $w $sch $sp $dir
    trace add variable ::arjita_dac_v write [list arjita_dac_dialog_edited $w]
    return [arjita_dialog_wait $w]
}

# the dialog's values in the state
proc arjita_dac_dialog_state {} {
    set st $::arjita_dac_st
    dict for {c v} [dict get $st cells] {
        dict set st cells $c role [string trim $::arjita_dac_v(role,$c)]
        dict for {k x} [dict get $v keys] {
            dict set st cells $c keys $k $::arjita_dac_v(key,$c,$k)
        }
    }
    foreach k {grid trunk} {
        set nets {}
        foreach x [split $::arjita_dac_v($k) ,] {
            if {[string trim $x] ne ""} { lappend nets [string trim $x] }
        }
        dict set st $k $nets
    }
    set shields {}
    foreach net [dict get $st shield_candidates] {
        if {$::arjita_dac_v(shield,$net)} { lappend shields $net }
    }
    dict set st shields $shields
    return $st
}

# an edit after a check: OK waits for the next check
proc arjita_dac_dialog_edited {w args} {
    if {![winfo exists $w]} { return }
    set ::arjita_dac_checked ""
    $w.b.ok configure -state disabled
}

proc arjita_dac_dialog_check {w sch sp dir} {
    set st [arjita_dac_dialog_state]
    if {[catch {arjita_dac_check $sch $sp $dir $st} r]} {
        set r [dict create changes {} problems [list "The check failed: $r"]]
    }
    set lines {}
    foreach c [dict get $r problems] { lappend lines "PROBLEM: $c" }
    if {[llength $lines]} { lappend lines "(OK is off until the check finds no problem: edit the values and Check again.)" "" }
    lappend lines "OK would set:"
    foreach c [dict get $r changes] { lappend lines "  [lindex $c 0]: [lindex $c 1]=[lindex $c 2]" }
    if {![llength [dict get $r changes]]} { lappend lines "  nothing (every key is already set)" }
    arjita_dialog_text $w.out $lines
    if {[llength [dict get $r problems]]} {
        set ::arjita_dac_checked ""
        $w.b.ok configure -state disabled
    } else {
        set ::arjita_dac_checked $st
        $w.b.ok configure -state normal
    }
}

proc arjita_dac_dialog_ok {w} {
    if {$::arjita_dac_checked eq ""} { return }
    set st $::arjita_dac_checked
    unset -nocomplain ::arjita_dac_v
    arjita_dialog_close $w [list 1 $st]
}

proc arjita_dac_settings {sch} {
    set title "Class settings: DAC"
    set sp [sfp_lvs_netlist $sch [sfp_work_dir $sch]]
    if {$sp eq ""} { return }
    set dir [file dirname $sch]
    if {[catch {arjita_dac_state [arjita_json_parse [arjita_class_text dac-setup $sp $dir --json]]} st]} {
        sfp_show_message $title "The DAC's cells could not be read:\n$st"
        return
    }
    lassign [arjita_dac_dialog $sch $sp $dir $st] ok st
    if {!$ok} { return }
    if {[catch {arjita_dac_write $sch $dir $st} msg]} {
        sfp_show_message $title "Nothing was written:\n$msg"
        return
    }
    sfp_show_message $title $msg
}

# --- Apply class setup -----------------------------------------------------------------------------

# {changes problems detect} of `preview setup` (changes: dicts target name key value why; detect:
# 1 when the class's setup lists the detect step); with `ticked` (a list of such changes), of those
# changes instead of the class's own proposal
proc arjita_setup_preview {sp cls args} {
    set cmd [list preview setup $sp $cls]
    if {[llength $args]} {
        set f "[file rootname $sp].class_actions.tsv"
        set fh [open $f w]
        fconfigure $fh -encoding utf-8
        foreach c [lindex $args 0] {
            set line [list set]
            foreach k {target name key value why} { lappend line [dict get $c $k] }
            puts $fh [join $line "\t"]
        }
        close $fh
        lappend cmd $f
    }
    set changes {}
    set problems {}
    set detect 0
    foreach r [arjita_class_rows {*}$cmd] {
        switch -- [lindex $r 0] {
            detect { set detect 1 }
            change {
                lappend changes [dict create target [lindex $r 1] name [lindex $r 2] key [lindex $r 3] \
                    value [lindex $r 4] why [lindex $r 5]]
            }
            problem { lappend problems [lindex $r 1] }
        }
    }
    return [dict create changes $changes problems $problems detect $detect]
}

proc arjita_setup_problems {sp cls ticked} {
    return [dict get [arjita_setup_preview $sp $cls $ticked] problems]
}

# What the dialog opens on: the class's changes; the problems of those changes (they keep OK
# off); and left_out, the first preview's problems its changes no longer have (an interleave
# group the placer would reject is already left out of them).
proc arjita_setup_open {sp cls} {
    set st [arjita_setup_preview $sp $cls]
    dict set st left_out {}
    if {[llength [dict get $st problems]]} {
        set again [arjita_setup_problems $sp $cls [dict get $st changes]]
        set left {}
        foreach p [dict get $st problems] {
            if {$p ni $again} { lappend left $p }
        }
        dict set st problems $again
        dict set st left_out $left
    }
    return $st
}

# {netlist name -> instance} (spiceprefix + name, as the netlist calls it) and the net labels
# and pins {net -> {instances}}
proc arjita_setup_names {} {
    set names [dict create]
    set labels [dict create]
    foreach line [split [xschem instance_list] "\n"] {
        if {[llength $line] < 1} { continue }
        lassign $line iname sym
        dict set names "[sfp_spiceprefix $iname]$iname" $iname
        dict set names "=$iname" $iname
        if {[file rootname [file tail $sym]] in {lab_pin lab_wire ipin opin iopin}} {
            set lab [xschem getprop instance $iname lab]
            if {$lab ne ""} { dict lappend labels $lab $iname }
        }
    }
    return [list $names $labels]
}

# the instances a change goes on: the CLI's names drop the netlist's leading X (sp2sch's
# schematic names), so the instance netlisted as X<name>, else the one named <name>
proc arjita_setup_targets {c names labels} {
    set name [dict get $c name]
    if {[dict get $c target] eq "label"} {
        return [expr {[dict exists $labels $name] ? [dict get $labels $name] : {}}]
    }
    foreach k [list X$name x$name =$name] {
        if {[dict exists $names $k]} { return [list [dict get $names $k]] }
    }
    return {}
}

# One undo step: push_undo, Detect primitives (quiet; when `detect`, the class's setup lists it),
# the properties (-fast: no undo step, no redraw each), one redraw. gate_contacts is left on an
# instance that sets its own.
proc arjita_setup_apply {changes {detect 1}} {
    xschem push_undo
    set detected [expr {$detect ? [sfp_detect_primitives quiet] : ""}]
    lassign [arjita_setup_names] names labels
    set done {}
    set kept {}
    set missing {}
    foreach c $changes {
        set targets [arjita_setup_targets $c $names $labels]
        if {![llength $targets]} {
            lappend missing "[dict get $c target] [dict get $c name]"
            continue
        }
        set key [dict get $c key]
        set value [dict get $c value]
        foreach t $targets {
            set old [xschem getprop instance $t $key]
            if {$key eq "gate_contacts" && $old ne ""} {
                lappend kept "$t: gate_contacts=$old"
                continue
            }
            if {$old eq $value} { continue }
            xschem setprop -fast instance $t $key $value
            lappend done "$t: $key=$value"
        }
    }
    xschem redraw
    return [dict create done $done kept $kept missing $missing detected $detected asked [llength $changes]]
}

proc arjita_setup_summary {r} {
    set out "Set (one undo step):"
    if {[llength [dict get $r done]]} {
        foreach x [dict get $r done] { append out "\n  $x" }
    } elseif {[dict get $r asked]} {
        append out "\n  nothing (every property already had its value)"
    } else {
        append out "\n  nothing (the class proposes no property here)"
    }
    if {[llength [dict get $r kept]]} {
        append out "\n\nKept (the instance sets its own):"
        foreach x [dict get $r kept] { append out "\n  $x" }
    }
    if {[llength [dict get $r missing]]} {
        append out "\n\nNot in this schematic (nothing set):"
        foreach x [dict get $r missing] { append out "\n  $x" }
    }
    if {[dict get $r detected] ne ""} {
        lassign [dict get $r detected] ran why
        if {$ran} {
            append out "\n\nDetect primitives ran (topo= tags; a saved topology's symm=)."
        } else {
            append out "\n\nDetect primitives failed (no topo tags or detected symmetry):\n[string range $why end-1500 end]"
        }
    }
    return $out
}

proc arjita_setup_dialog {cls sp st} {
    set w .arjita_setup
    arjita_dialog_open $w "Apply class setup: $cls"
    unset -nocomplain ::arjita_setup_tick
    set ::arjita_setup_changes [dict get $st changes]
    set n [llength $::arjita_setup_changes]
    if {![dict get $st detect]} {
        set head "OK sets the ticked properties, as one undo step (Edit > Undo takes it all back).\
            Untick what you do not want."
    } elseif {$n} {
        set head "OK runs Detect primitives and sets the ticked properties, as one undo step\
            (Edit > Undo takes it all back). Untick what you do not want."
    } else {
        set head "No property to set here: OK runs Detect primitives (topo= tags; a saved topology's\
            symm=), as one undo step (Edit > Undo takes it back)."
    }
    label $w.head -justify left -anchor w -wraplength 640 -text $head
    pack $w.head -fill x -padx 10 -pady {10 6}
    frame $w.l
    text $w.l.t -width 90 -height [expr {min(max($n * 3, 2), 24)}] -wrap word -yscrollcommand [list $w.l.y set]
    scrollbar $w.l.y -command [list $w.l.t yview]
    pack $w.l.y -side right -fill y
    pack $w.l.t -side left -fill both -expand 1
    set i 0
    foreach c $::arjita_setup_changes {
        set ::arjita_setup_tick($i) 1
        set what [expr {[dict get $c target] eq "label" ? "net [dict get $c name] (labels)" : [dict get $c name]}]
        checkbutton $w.l.t.c$i -text "$what: [dict get $c key]=[dict get $c value]" \
            -variable ::arjita_setup_tick($i) -command [list arjita_setup_dialog_check $w $cls $sp]
        $w.l.t window create end -window $w.l.t.c$i
        $w.l.t insert end "\n      [dict get $c why]\n"
        incr i
    }
    if {!$n} { $w.l.t insert end "No changes." }
    $w.l.t configure -state disabled
    pack $w.l -fill both -expand 1 -padx 10
    if {[llength [dict get $st left_out]]} {
        message $w.left -width 640 -text "Left out:\n[join [dict get $st left_out] "\n"]"
        pack $w.left -padx 10 -pady 4 -anchor w
    }
    label $w.problems -foreground red3 -justify left -anchor w -wraplength 640
    pack $w.problems -fill x -padx 10 -pady 4
    frame $w.b
    button $w.b.ok -text OK -width 8 -command [list arjita_setup_dialog_ok $w]
    button $w.b.cancel -text Cancel -width 8 -command [list arjita_dialog_close $w {0 {}}]
    pack $w.b.ok $w.b.cancel -side left -padx 6
    pack $w.b -pady 8
    arjita_setup_dialog_problems $w [dict get $st problems]
    return [arjita_dialog_wait $w]
}

proc arjita_setup_ticked {} {
    set out {}
    set i 0
    foreach c $::arjita_setup_changes {
        if {$::arjita_setup_tick($i)} { lappend out $c }
        incr i
    }
    return $out
}

proc arjita_setup_dialog_problems {w problems} {
    if {[llength $problems]} {
        $w.problems configure -text "Problems (OK is off until they are gone: untick the change concerned):\n- [join $problems "\n- "]"
        $w.b.ok configure -state disabled
    } else {
        $w.problems configure -text ""
        $w.b.ok configure -state normal
    }
}

# a tick changed: check the ticked changes again
proc arjita_setup_dialog_check {w cls sp} {
    $w.b.ok configure -state disabled
    if {[catch {arjita_setup_problems $sp $cls [arjita_setup_ticked]} p]} {
        set p [list "The check failed: $p"]
    }
    arjita_setup_dialog_problems $w $p
}

proc arjita_setup_dialog_ok {w} {
    arjita_dialog_close $w [list 1 [arjita_setup_ticked]]
}

proc arjita_class_apply_setup {} {
    set title "Apply class setup"
    set sch [arjita_class_schematic $title]
    if {$sch eq ""} { return }
    set cls [arjita_class_known $title $sch]
    if {$cls eq ""} { return }
    set sp [sfp_lvs_netlist $sch [sfp_work_dir $sch]]
    if {$sp eq ""} { return }
    if {[catch {arjita_setup_open $sp $cls} st]} {
        sfp_show_message $title "The class setup could not be read:\n$st"
        return
    }
    set detect [dict get $st detect]
    if {!$detect && ![llength [dict get $st changes]] && ![llength [dict get $st problems]]
        && ![llength [dict get $st left_out]]} {
        sfp_show_message $title "The $cls class proposes no changes for this schematic."
        return
    }
    lassign [arjita_setup_dialog $cls $sp $st] ok chosen
    if {!$ok || (![llength $chosen] && !$detect)} { return }
    sfp_show_message $title [arjita_setup_summary [arjita_setup_apply $chosen $detect]]
}
