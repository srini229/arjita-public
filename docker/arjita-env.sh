# Arjita tools (/opt/arjita: placer, router, gui -- one repository). The
# desktop session starts from a login shell (`su -`), which drops the image's
# ENV, so set it here too.
export ARJITA_ROOT=/opt/arjita
export SFP_ROOT=/opt/arjita/placer
export HANAN_ROUTER_DIR=/opt/arjita/router
export HANAN_LAYERS_JSON=/opt/arjita/placer/bench/primitives/lib/sky130.layers.json
# KLayout's "Run Magic LVS": the course script, with spiral inductors made
# comparable first (unchanged without any)
export MAGIC_LVS_SCRIPT=/opt/arjita/placer/bench/circuits/run_magic_lvs_ind.sh
# the router binary, and arjita (pack / unpack / info) + arjita-gui (the launcher)
case ":$PATH:" in
  *:/opt/arjita/router:*) ;;
  *) export PATH="/opt/arjita/router:$PATH" ;;
esac
case ":$PATH:" in
  *:/opt/arjita/gui/bin:*) ;;
  *) export PATH="/opt/arjita/gui/bin:$PATH" ;;
esac
