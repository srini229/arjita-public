### The xschem side of the xschem <-> KLayout mailbox -- the same files as
### bench/circuits/arjita_link.py (read its docstring): heartbeats
### <work_dir>/link/<role>.json (xschem.json; klayout-<schematic stem>.json,
### one per linked schematic), one JSON file per message in
### <work_dir>/link/to_<role>/, written to a .tmp-* name and renamed. Plain
### Tcl (no xschem, no Tk), so it is tested under tclsh.

set arjita_stale_after_s 10.0
set arjita_xschem_msg_max_age_s 600
set arjita_seq 0

proc arjita_link_dir {work_dir} {
    return [file join $work_dir link]
}

# The heartbeat role of a KLayout linked to `sch` (arjita_link.klayout_role).
proc arjita_klayout_role {sch} {
    return "klayout-[file rootname [file tail $sch]]"
}

# When a message was sent, from its file name (<10-digit s>.<6-digit us>-...);
# "" if the name has no time. Read as decimal: the digits have leading zeros.
proc arjita_message_time {path} {
    if {![regexp {^([0-9]{10})\.([0-9]{6})-} [file tail $path] -> s us]} { return "" }
    scan $s %d s
    scan $us %d us
    return [expr {$s + $us / 1e6}]
}

proc arjita_json_str {s} {
    set out ""
    foreach c [split $s ""] {
        scan $c %c n
        switch -- $c {
            "\\" { append out "\\\\" }
            "\"" { append out "\\\"" }
            "\b" { append out "\\b" }
            "\f" { append out "\\f" }
            "\n" { append out "\\n" }
            "\r" { append out "\\r" }
            "\t" { append out "\\t" }
            default {
                if {$n < 32} { append out [format "\\u%04x" $n] } else { append out $c }
            }
        }
    }
    return "\"$out\""
}

# The text between the quotes of a JSON string -> the string, every escape
# decoded in one left-to-right pass (so \\u00e9 stays backslash + u00e9).
proc arjita_json_unescape {s} {
    set out ""
    set i 0
    set n [string length $s]
    while {$i < $n} {
        set c [string index $s $i]
        if {$c ne "\\" || $i + 1 >= $n} { append out $c; incr i; continue }
        set e [string index $s [expr {$i + 1}]]
        incr i 2
        switch -- $e {
            b { append out "\b" }
            f { append out "\f" }
            n { append out "\n" }
            r { append out "\r" }
            t { append out "\t" }
            u {
                set hex [string range $s $i [expr {$i + 3}]]
                if {![string is xdigit -strict $hex] || [string length $hex] != 4} { append out "\\u"; continue }
                scan $hex %x cp
                incr i 4
                if {$cp >= 0xD800 && $cp < 0xDC00 && [string range $s $i [expr {$i + 1}]] eq "\\u"} {
                    set hex2 [string range $s [expr {$i + 2}] [expr {$i + 5}]]
                    if {[string is xdigit -strict $hex2] && [string length $hex2] == 4} {
                        scan $hex2 %x lo
                        if {$lo >= 0xDC00 && $lo < 0xE000} {
                            set cp [expr {0x10000 + (($cp - 0xD800) << 10) + ($lo - 0xDC00)}]
                            incr i 6
                        }
                    }
                }
                append out [format %c $cp]
            }
            default { append out $e }
        }
    }
    return $out
}

# A flat JSON object -> dict (string and number values; what both sides write).
proc arjita_json_dict {text} {
    set d [dict create]
    set re {"([^"\\]*)"\s*:\s*("((?:[^"\\]|\\.)*)"|-?[0-9][0-9.eE+-]*)}
    foreach {all key raw str} [regexp -all -inline $re $text] {
        if {[string index $raw 0] eq "\""} {
            dict set d $key [arjita_json_unescape $str]
        } else {
            dict set d $key $raw
        }
    }
    return $d
}

proc arjita_json_field {text key} {
    set d [arjita_json_dict $text]
    return [expr {[dict exists $d $key] ? [dict get $d $key] : ""}]
}

proc arjita_write_atomic {path text} {
    global arjita_seq
    set dir [file dirname $path]
    file mkdir $dir
    set tmp [file join $dir ".tmp-[pid]-[incr arjita_seq]"]
    set f [open $tmp w]
    fconfigure $f -encoding utf-8
    puts -nonewline $f $text
    close $f
    file rename -force $tmp $path
}

proc arjita_now {} {
    return [expr {[clock microseconds] / 1e6}]
}

proc arjita_beat {work_dir role info} {
    set fields {}
    dict for {k v} $info { lappend fields "[arjita_json_str $k]: [arjita_json_str $v]" }
    lappend fields "\"role\": [arjita_json_str $role]" "\"pid\": [pid]" \
        "\"host\": [arjita_json_str [info hostname]]" "\"ts\": [format %.6f [arjita_now]]"
    arjita_write_atomic [file join [arjita_link_dir $work_dir] "$role.json"] "\{[join $fields {, }]\}"
}

proc arjita_pid_alive {pid} {
    if {![string is integer -strict $pid]} { return 1 }
    if {![catch {exec kill -0 $pid} err]} { return 1 }
    # only "No such process" means dead; EPERM (another user's process) is alive
    return [expr {![string match "*No such process*" $err]}]
}

# The other tool's heartbeat dict if it is alive, else "".
proc arjita_peer {work_dir role} {
    global arjita_stale_after_s
    set path [file join [arjita_link_dir $work_dir] "$role.json"]
    if {[catch {set f [open $path r]; fconfigure $f -encoding utf-8; set text [read $f]; close $f}]} { return "" }
    set d [arjita_json_dict $text]
    if {![dict exists $d ts] || ![string is double -strict [dict get $d ts]]} { return "" }
    if {[arjita_now] - [dict get $d ts] > $arjita_stale_after_s} { return "" }
    if {[dict exists $d host] && [dict get $d host] eq [info hostname]
        && [dict exists $d pid] && ![arjita_pid_alive [dict get $d pid]]} { return "" }
    return $d
}

proc arjita_send {work_dir to_role type body} {
    global arjita_seq
    set us [clock microseconds]
    set name [format "%010d.%06d-%d-%04d-%s.json" [expr {$us / 1000000}] [expr {$us % 1000000}] \
        [pid] [expr {[incr arjita_seq] % 10000}] $type]
    set fields [list "\"type\": [arjita_json_str $type]"]
    dict for {k v} $body { lappend fields "[arjita_json_str $k]: [arjita_json_str $v]" }
    set path [file join [arjita_link_dir $work_dir] "to_$to_role" $name]
    arjita_write_atomic $path "\{[join $fields {, }]\}"
    return $path
}

# {path dict} pairs waiting for `role`, oldest first; unreadable -> link/bad/.
proc arjita_receive {work_dir role} {
    set inbox [file join [arjita_link_dir $work_dir] "to_$role"]
    set out {}
    foreach path [lsort [glob -nocomplain -directory $inbox -types f *.json]] {
        if {[string match ".tmp-*" [file tail $path]]} { continue }
        set text ""
        catch {set f [open $path r]; fconfigure $f -encoding utf-8; set text [read $f]; close $f}
        set d [arjita_json_dict $text]
        if {![string match "\{*\}" [string trim $text]] || ![dict exists $d type]} {
            set bad [file join [arjita_link_dir $work_dir] bad]
            file mkdir $bad
            catch {file rename -force $path [file join $bad [file tail $path]]}
            continue
        }
        lappend out [list $path $d]
    }
    return $out
}

proc arjita_done {path} {
    catch {file delete $path}
}
