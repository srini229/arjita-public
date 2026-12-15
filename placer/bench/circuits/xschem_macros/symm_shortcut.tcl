proc ask_symm_value {default_val} {
    set w .symm_dialog
    catch {destroy $w}
    toplevel $w
    wm title $w "Set symm= on selection"
    label $w.l -text "symm value (e.g. V1:diffpair):"
    entry $w.e -width 24
    $w.e insert 0 $default_val
    $w.e selection range 0 end
    pack $w.l $w.e -padx 8 -pady 4
    set ::symm_dialog_result ""
    bind $w.e <Return> { set ::symm_dialog_result [.symm_dialog.e get]; destroy .symm_dialog }
    button $w.ok -text OK -command { set ::symm_dialog_result [.symm_dialog.e get]; destroy .symm_dialog }
    pack $w.ok -pady 4
    focus $w.e
    grab $w
    tkwait window $w
    return $::symm_dialog_result
}

proc set_symm_on_selection {} {
    set sel [xschem selected_set]
    if {[llength $sel] == 0} {
        puts "set_symm_on_selection: nothing selected -- select one or more instances first"
        return
    }
    # pre-fill with the first selected instance's current value, if any, so
    # nudging an existing tag (e.g. fixing a typo) doesn't require retyping it
    set current [xschem getprop instance [lindex $sel 0] symm]
    set val [ask_symm_value $current]
    if {$val eq ""} { return }
    foreach inst $sel {
        xschem setprop instance $inst symm $val
        # now the user's: Detect primitives no longer replaces or clears it
        if {[xschem getprop instance $inst symm_auto] ne ""} { xschem setprop instance $inst symm_auto }
    }
    xschem redraw
    puts "set symm=$val on: $sel"
}

# Toggle pwr_grid=1 on the selected net labels (ipin/opin/iopin/lab_pin...):
# every net so marked gets a power-grid strap mesh from KLayout's
# Generate Power Grid. Set when any selected label lacks it, else cleared.
proc toggle_pwr_grid_on_selection {} {
    set labels {}
    foreach inst [xschem selected_set] {
        if {[xschem getprop instance $inst lab] ne ""} { lappend labels $inst }
    }
    if {[llength $labels] == 0} {
        puts "toggle_pwr_grid_on_selection: select one or more net labels/pins first"
        return
    }
    set all_on 1
    foreach inst $labels {
        set v [xschem getprop instance $inst pwr_grid]
        if {$v eq "" || $v eq "0"} { set all_on 0 }
    }
    foreach inst $labels {
        if {$all_on} {
            xschem setprop instance $inst pwr_grid
        } else {
            xschem setprop instance $inst pwr_grid 1
        }
    }
    xschem redraw
    puts "pwr_grid=[expr {$all_on ? {(cleared)} : 1}] on: $labels"
}

# One "Arjita" menu shared by every Arjita script (this one and
# sfp_place.tcl): whichever is sourced first creates it, the other adds to it.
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

proc add_symm_menu {} {
    set m [arjita_menu]
    $m add command -label "Set symmetry" \
        -accelerator "Ctrl+Shift+Y" -command { set_symm_on_selection }
    $m add command -label "Toggle power-grid" \
        -accelerator "Ctrl+Shift+G" -command { toggle_pwr_grid_on_selection }
}

add_symm_menu
bind [xschem get current_win_path] <Control-Shift-Y> { set_symm_on_selection }
bind [xschem get current_win_path] <Control-Shift-G> { toggle_pwr_grid_on_selection }
