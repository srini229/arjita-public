# Export / Import of .arjita design bundles from xschem's Arjita menu. The work
# is done by the arjita CLI (pack / unpack --json; see arjita_cli_path).

# arjita_with_repo_env (KLayout's environment), when sfp_place.tcl has not
# sourced it already
if {[info commands arjita_with_repo_env] eq ""} {
    source [file join [file dirname [file normalize [info script]]] arjita_env.tcl]
}

# --- a small JSON reader (xschem's Tcl may lack the json package) ------------
# Returns a Tcl value: objects -> dict, arrays -> list, strings -> string,
# numbers -> number, true/false -> 1/0, null -> "". Handles \" \\ \/ \b \f \n
# \r \t and \uXXXX (surrogate pairs included).
proc arjita_json_parse {text} {
    set pos 0
    set v [arjita_json_value $text pos]
    return $v
}

proc arjita_json_ws {text posVar} {
    upvar 1 $posVar pos
    while {[string is space -strict [string index $text $pos]]} { incr pos }
}

proc arjita_json_value {text posVar} {
    upvar 1 $posVar pos
    arjita_json_ws $text pos
    set c [string index $text $pos]
    switch -exact -- $c {
        "\{" {
            incr pos
            set d [dict create]
            arjita_json_ws $text pos
            if {[string index $text $pos] eq "\}"} { incr pos; return $d }
            while 1 {
                arjita_json_ws $text pos
                set k [arjita_json_string $text pos]
                arjita_json_ws $text pos
                if {[string index $text $pos] ne ":"} { error "JSON: ':' expected at $pos" }
                incr pos
                dict set d $k [arjita_json_value $text pos]
                arjita_json_ws $text pos
                set c [string index $text $pos]
                incr pos
                if {$c eq "\}"} { return $d }
                if {$c ne ","} { error "JSON: ',' or '\}' expected at $pos" }
            }
        }
        "\[" {
            incr pos
            set l {}
            arjita_json_ws $text pos
            if {[string index $text $pos] eq "\]"} { incr pos; return $l }
            while 1 {
                lappend l [arjita_json_value $text pos]
                arjita_json_ws $text pos
                set c [string index $text $pos]
                incr pos
                if {$c eq "\]"} { return $l }
                if {$c ne ","} { error "JSON: ',' or '\]' expected at $pos" }
            }
        }
        "\"" { return [arjita_json_string $text pos] }
        default {
            if {![regexp -start $pos {\A(null|true|false|-?[0-9][0-9.eE+-]*)} $text lit]} {
                error "JSON: unexpected character at $pos"
            }
            incr pos [string length $lit]
            switch -exact -- $lit { null { return "" } true { return 1 } false { return 0 } }
            return $lit
        }
    }
}

proc arjita_json_string {text posVar} {
    upvar 1 $posVar pos
    if {[string index $text $pos] ne "\""} { error "JSON: string expected at $pos" }
    incr pos
    set out ""
    while 1 {
        set c [string index $text $pos]
        if {$c eq ""} { error "JSON: unterminated string" }
        incr pos
        if {$c eq "\""} { return $out }
        if {$c ne "\\"} { append out $c; continue }
        set e [string index $text $pos]
        incr pos
        switch -exact -- $e {
            b { append out "\b" }
            f { append out "\f" }
            n { append out "\n" }
            r { append out "\r" }
            t { append out "\t" }
            u {
                set cp [scan [string range $text $pos [expr {$pos + 3}]] %x]
                incr pos 4
                if {$cp >= 0xD800 && $cp < 0xDC00 &&
                    [string range $text $pos [expr {$pos + 1}]] eq "\\u"} {
                    set lo [scan [string range $text [expr {$pos + 2}] [expr {$pos + 5}]] %x]
                    if {$lo >= 0xDC00 && $lo < 0xE000} {
                        set cp [expr {0x10000 + (($cp - 0xD800) << 10) + ($lo - 0xDC00)}]
                        incr pos 6
                    }
                }
                append out [format %c $cp]
            }
            default { append out $e }
        }
    }
}

# The value of a top-level key of the CLI's one-line JSON ("" when absent/null).
proc arjita_json_get {json key} {
    if {[catch {arjita_json_parse $json} d] || ![string is list -strict $d]} { return "" }
    if {[catch {dict get $d $key} v]} { return "" }
    return $v
}

# Run `arjita <args> --json`. stderr goes to a temp file, so a warning line can
# never corrupt the JSON on stdout. Returns the last stdout line; on failure
# raises an error with the CLI's message.
# The arjita CLI of this checkout: <repo>/gui/bin/arjita beside this placer
# (the unified layout), else <placer>/bin/arjita (the placer on its own); else
# $ARJITA_ROOT/gui/bin/arjita (a shell's may name another checkout, so it
# comes last). The first that exists.
proc arjita_cli_path {} {
    global sfp_root
    set cands [list [file normalize [file join $sfp_root .. gui bin arjita]] [file join $sfp_root bin arjita]]
    if {[info exists ::env(ARJITA_ROOT)] && $::env(ARJITA_ROOT) ne ""} {
        lappend cands [file join $::env(ARJITA_ROOT) gui bin arjita]
    }
    foreach c $cands {
        if {[file isfile $c]} { return $c }
    }
    return [lindex $cands 1]
}

proc arjita_bundle_cli {args} {
    global sfp_python
    set cmd [list $sfp_python [arjita_cli_path] {*}$args --json]
    set errf [file tempfile errpath]
    close $errf
    set failed [catch {exec {*}$cmd 2> $errpath} out]
    set fh [open $errpath r]
    set err [string trim [read $fh]]
    close $fh
    file delete -force $errpath
    if {$failed} {
        # a non-zero exit: the CLI's "arjita: <message>" is on stderr
        set msg [expr {$err ne "" ? $err : $out}]
        return -code error [string trim [regsub {^arjita:\s*} $msg ""]]
    }
    return [lindex [split [string trim $out] "\n"] end]
}

proc arjita_bundle_warnings {json} {
    if {[catch {arjita_json_parse $json} d] || ![string is list -strict $d]} { return {} }
    if {[catch {dict get $d warnings} w]} { return {} }
    return $w
}

proc arjita_bundle_message {head json} {
    set text $head
    # pack's "carried N extra files (X MB)"
    set note [arjita_json_get $json extras_note]
    if {$note ne ""} { append text "\n$note" }
    set w [arjita_bundle_warnings $json]
    if {[llength $w]} {
        append text "\n\nWarnings:"
        foreach x $w { append text "\n- $x" }
    }
    return $text
}

proc arjita_bundle_export {} {
    set sch [xschem get schname]
    if {$sch eq "" || [file extension $sch] ne ".sch"} {
        sfp_show_message "Export design" "Open a schematic (.sch) first."
        return
    }
    # the export packs the files on disk: unsaved edits are asked about first
    if {[xschem get modified] eq "1"} {
        set a [tk_dialog .arjita_export_ask "Export design" \
            "The schematic has unsaved changes. The export packs the files on disk.\n\nSave it first, or export the saved file?" \
            questhead 0 Save "Export the saved file" Cancel]
        if {$a == 0} {
            xschem save
            if {[xschem get modified] eq "1"} {
                sfp_show_message "Export design" "The schematic was not saved: nothing exported."
                return
            }
        } elseif {$a != 1} {
            return
        }
    }
    set dir [tk_chooseDirectory -title "Export design to folder" -mustexist 1]
    if {$dir eq ""} { return }
    if {[catch {arjita_bundle_cli pack [file normalize $sch] -o $dir} out]} {
        sfp_show_message "Export design" "Export failed:\n$out"
        return
    }
    sfp_show_message "Export design" \
        [arjita_bundle_message "Written: [arjita_json_get $out root]" $out]
}

proc arjita_bundle_import {} {
    set f [tk_getOpenFile -title "Import design" -filetypes {{{Arjita design} {.arjita}}}]
    if {$f eq ""} { return }
    set dir [tk_chooseDirectory -title "Unpack into (an empty folder)"]
    if {$dir eq ""} { return }
    if {[catch {arjita_bundle_cli unpack $f -o $dir} out]} {
        sfp_show_message "Import design" "Import failed:\n$out"
        return
    }
    set sch [arjita_json_get $out schematic]
    set layout [arjita_json_get $out layout]
    if {$sch eq ""} {
        sfp_show_message "Import design" "Import produced no schematic."
        return
    }
    sfp_open_schematic $sch
    set note ""
    if {$layout ne ""} {
        global sfp_klayout sfp_root
        set log [file join [file dirname $sch] arjita_work klayout_launch.log]
        file mkdir [file dirname $log]
        # with this checkout's $HANAN_ROUTER_DIR etc. (arjita_env.tcl)
        if {[catch {arjita_with_repo_env $sfp_root {exec $sfp_klayout -e $layout >& $log &}} err]} {
            set note "\nKLayout could not be started: $err"
        }
    }
    set w [arjita_bundle_warnings $out]
    if {[llength $w] || $note ne ""} {
        sfp_show_message "Import design" \
            [arjita_bundle_message "Unpacked: $sch$note" $out]
    }
}

proc add_arjita_bundle_menu {} {
    set m [arjita_menu]
    $m add separator
    $m add command -label "Export design (.arjita)..." -command { arjita_bundle_export }
    $m add command -label "Import design (.arjita)..." -command { arjita_bundle_import }
}
