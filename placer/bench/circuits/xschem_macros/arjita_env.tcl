### The environment KLayout starts with from xschem (sfp_place.tcl's Place &
### Legalize, arjita_bundle.tcl's Import): this checkout's paths for
### $ARJITA_ROOT, $SFP_ROOT, $HANAN_ROUTER_DIR and $HANAN_LAYERS_JSON, as
### env.sh sets them. xschem may have been started from a shell that still
### names an older checkout (the old standalone router's bin/ has no
### klayout_net_cache.py: the Nets panel would not load). Sourced by both.

# what the router's KLayout macros import from its bin/
set arjita_router_modules {klayout_autocomplete.py klayout_net_actions.py klayout_net_cache.py gen_pwr_grid.py}

# 1 when every relative path in args is a file under dir
proc arjita_has {dir args} {
    if {$dir eq ""} { return 0 }
    foreach r $args {
        if {![file isfile [file join $dir $r]]} { return 0 }
    }
    return 1
}

# 1 when `value` has what this checkout's tools need for variable `var`
proc arjita_path_ok {var value} {
    global arjita_router_modules
    set bin {}
    set rbin {}
    foreach m $arjita_router_modules {
        lappend bin [file join bin $m]
        lappend rbin [file join router bin $m]
    }
    switch -- $var {
        ARJITA_ROOT {
            return [arjita_has $value [file join gui bin arjita] \
                        [file join placer bench circuits arjita_link.py] {*}$rbin]
        }
        SFP_ROOT {
            return [arjita_has $value [file join bench circuits arjita_link.py] \
                        [file join bench circuits klayout_macros arjita_link_app.py] \
                        [file join bench circuits klayout_macros eco_apply.py]]
        }
        HANAN_ROUTER_DIR { return [arjita_has $value {*}$bin] }
        HANAN_LAYERS_JSON { return [expr {$value ne "" && [file isfile $value]}] }
    }
    return 0
}

# This checkout's value for each variable: the placer at sfp_root; the rest
# only in the unified Arjita repository (sfp_root/..).
proc arjita_repo_values {sfp_root} {
    set placer [file normalize $sfp_root]
    set root [file dirname $placer]
    set vals [dict create SFP_ROOT $placer]
    if {[arjita_has $root [file join router bin klayout_autocomplete.py] \
             [file join placer bench circuits arjita_link.py]]} {
        dict set vals ARJITA_ROOT $root
        dict set vals HANAN_ROUTER_DIR [file join $root router]
        dict set vals HANAN_LAYERS_JSON [file join $root placer bench primitives lib sky130.layers.json]
    }
    return $vals
}

# Run `script` in the caller with ::env carrying this checkout's paths: an
# unset variable is set; one naming a path that lacks what this checkout's
# tools need is replaced, and a "sfp: " line says so (once per value); one
# naming a complete path (the user's own choice) is kept. ::env is restored
# afterwards, so xschem's own environment is unchanged. Returns the script's
# result; its error propagates.
proc arjita_with_repo_env {sfp_root script} {
    global arjita_env_said
    set saved {}
    dict for {var want} [arjita_repo_values $sfp_root] {
        if {![arjita_path_ok $var $want]} { continue }
        set had [info exists ::env($var)]
        set have [expr {$had ? $::env($var) : ""}]
        if {$have ne "" && [arjita_path_ok $var $have]} { continue }
        dict set saved $var [list $had $have]
        if {$have ne "" && ![info exists arjita_env_said($var,$have)]} {
            set arjita_env_said($var,$have) 1
            puts "sfp: tools' environment: \$$var=$have -> $want (the inherited path lacks this Arjita's files)"
        }
        set ::env($var) $want
    }
    try {
        return [uplevel 1 $script]
    } finally {
        dict for {var old} $saved {
            if {[lindex $old 0]} { set ::env($var) [lindex $old 1] } else { unset ::env($var) }
        }
    }
}
