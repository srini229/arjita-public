# EE5311 + Arjita image

`srampr/ee5311_iitm:jul_nov_2026` plus the Arjita analog layout tools, built
from this repository and installed as `/opt/arjita/{placer,router,gui}`. It is
published as `srampr/arjita-public:latest` ([Run](#run)).

| Part | Where | In the GUI |
|---|---|---|
| placer | `/opt/arjita/placer` | xschem **Arjita** menu: Place & Legalize... (Ctrl+Shift+P; its dialog has Auto place on save (also Ctrl+S; off until ticked), the effort: auto / fast / normal / high (starts and CP-SAT repack; the first save places at the chosen effort, later saves at fast) and From scratch), Set symmetry (Ctrl+Shift+Y), Toggle power-grid (Ctrl+Shift+G), Detect primitives (Ctrl+Shift+D; a tick: again to clear), Interleave selection as group... (Ctrl+Shift+I), Save schematic as topology..., Export / Import design (.arjita); KLayout **Arjita** menu: Link to Schematic..., Open Schematic, Export design (.arjita) |
| router | `/opt/arjita/router` | KLayout **Arjita** menu: Generate Power Grid, Create Corridor (Ctrl+Shift+C), Route Net (Ctrl+Shift+M), Route All Nets, Route Hierarchy, Nets Panel (Ctrl+Shift+N); KLayout **Sky130** menu: Route as Bus..., Run Magic LVS (placement) |
| gui | `/opt/arjita/gui` | `arjita` (pack / unpack / info) and `arjita-gui` (the launcher; also in the desktop's application menu) |

The image sets `ARJITA_ROOT=/opt/arjita`, `SFP_ROOT`, `HANAN_ROUTER_DIR`,
`HANAN_LAYERS_JSON`, `MAGIC_LVS_SCRIPT` and `PATH` (`gui/bin`, `router`), both
as `ENV` and in `/etc/profile.d/arjita.sh` (login shells). `/opt/arjita/signal_flow_placer`
and `/opt/arjita/hanan_router` are symlinks to `placer` and `router`, for homes
saved with the earlier two-repository image.

## Build

    ./build.sh            # stages committed sources (git archive of this
                          # repository), builds, tags
                          # srampr/ee5311_iitm:jul_nov_2026-arjita; never pushes

`REF` picks another commit, `TAG` another tag, `BASE` another base.
`/opt/arjita/VERSIONS` and the image label `arjita.commit` record the commit
used (and `VERSIONS` where this repository was taken from).

    ./check-image.sh [image]   # default: the tag above

runs the four demos in a throwaway container of the image, the way the menus
do: Place & Legalize, the KLayout build, Generate Power Grid where the README
has it, Route All Nets, Magic LVS. It prints one line per circuit and PASS
only if every one ends in "Circuits match uniquely.", KLayout's LVS browser
agrees (below), and the desktop answers on noVNC; what it wrote is in
`check-out/`.

### The two Magic LVS entries of the Sky130 menu

- **Run Magic LVS (placement)** is Arjita's: it runs Magic and netgen on the
  layout as it is in KLayout, against the placement's own netlist, and reports
  netgen's verdict.
- **Run Magic LVS** is the course's: it runs the same two tools on the file on
  disk and a netlist you pick, then shows KLayout's own comparison of Magic's
  netlist in the LVS browser, not netgen's verdict (that is in `comp.out` and
  on the terminal). The base image's converter for that browser
  (`/cad/share/pdk/scripts/magic_lvs_to_lvsdb.py`) took every finger and every
  `m` copy of a transistor for a device of its own, so any layout with `nf` or
  `m` above 1 showed as a mismatch there while netgen matched.
  `patches/magic_lvs_to_lvsdb.patch` is applied to it when this image is built
  (parallel devices are merged on both sides and `m` is applied, as netgen
  does); `check-image.sh` runs the converter on each demo and wants "match".
  The same patch applies to the course image's own copy of the script.

### arm64 (Apple silicon)

The base image is multi-arch. Two ways:

    PLATFORM=linux/arm64 ./build.sh    # here, under qemu (slow): tag ...-arjita-arm64

or build natively on the Mac from a self-contained copy of this directory:

    STAGE_ONLY=1 ./build.sh            # here: stage src/{placer,router,gui}.tar + src/VERSIONS
    # copy the directory (Dockerfile, .dockerignore, arjita-env.sh,
    # build-staged.sh, patches/, src/) to the Mac, then there:
    ./build-staged.sh                  # tag srampr/ee5311_iitm:jul_nov_2026-arjita-arm64

arm64 differences: gdstk has no arm64 wheel on PyPI, so a `wheels` stage
compiles it (plus the libqhull-r8.0 runtime); z3-solver is 4.13.0.0, the
nearest release with an arm64 wheel (amd64 keeps 4.13.3.0).

## Built by GitHub Actions

`.github/workflows/docker-image.yml` builds the image for linux/amd64 and
linux/arm64, each on its own native runner with `build.sh` (no emulation),
runs `check-image.sh` in it, and pushes it to Docker Hub:

    srampr/arjita-public:<tag>-amd64
    srampr/arjita-public:<tag>-arm64
    srampr/arjita-public:<tag>           # both: docker pulls the one for the machine

- Every push to `main`, so every merged pull request: pushed as `latest`,
  which is then the image of `main`'s newest commit (about six minutes per
  architecture). If the check fails, nothing is pushed and `latest` stays as
  it was.
- By hand: Actions > Docker image > Run workflow. The tag is `latest` unless
  changed there; untick "Push to Docker Hub" to build and check only.
- A git tag `v*` pushes that tag, and `latest`.
- A pull request that touches the build or a demo is built and checked;
  nothing is pushed.

An image is pushed only after its check passed. Pushing needs two repository
secrets, the Docker Hub user and an access token that may write to
`srampr/arjita-public`:

    gh secret set DOCKERHUB_USERNAME --body <user>
    gh secret set DOCKERHUB_TOKEN          # asks for the token

## Run

    mkdir -p ~/arjita
    docker run -d --name arjita \
        -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" -e HOST_USER="$(whoami)" \
        -v ~/arjita:/home/"$(whoami)"/arjita \
        -p 127.0.0.1:6080:6080 -p 127.0.0.1:5999:5901 \
        srampr/arjita-public:latest

    docker rm -f arjita        # stop it; ~/arjita stays, the rest of the home does not

`~/arjita` is the folder the container shares with your machine: the same name
on both sides, and where the desktop's terminal opens. Keep your designs there
(the demos: copy `demo/` into it). The container's user has your name and ids,
so the files are yours on both sides.

`srampr/arjita-public:latest` is the image the workflow pushed, the same name
on a PC and on an Apple-silicon Mac; an image built here with `./build.sh` is
`srampr/ee5311_iitm:jul_nov_2026-arjita`.

### The desktop: a VNC client or a browser (noVNC)

The container runs an Xfce desktop, served two ways (both come with the base
image; its VNC password applies to both):

| | Port in the container | Open |
|---|---|---|
| VNC | 5901 | a VNC client on the port it is published to (above: `localhost:5999`) |
| noVNC | 6080 | a browser: `http://localhost:6080/vnc.html`, then Connect |

`VIEW_MODE=vnc` in the container's environment turns noVNC off; unset (or
`both`) leaves it on. A port has to be published (`-p`) to be reached from
outside the container. `127.0.0.1:` keeps both ports to this machine; without
it they are open to the network, behind the VNC password only (noVNC is plain
http).

`check-image.sh` checks both: noVNC (the page is served on 6080 and its
WebSocket reaches the VNC server) and that the desktop's terminal opens in
`~/arjita`.

### With the EE5311 course's `compose.sh`

    EE5311_IMAGE=srampr/arjita-public:latest \
    EE5311_SAVED=srampr/ee5311_iitm:arjita-saved <path to>/compose.sh up

It needs two changes for this image: the course's script shares `~/ee5311`,
this image's folder is `~/arjita`, so make its `volumes` line
`${HOME}/arjita:/home/${HOST_USER}/arjita` (and its `mkdir`); and add
`"6080:6080"` to its `ports` for noVNC if it publishes only the VNC port.
Give it its own `EE5311_SAVED`: `compose.sh up` starts from the saved snapshot
when one exists, so with the default `:saved` you'd get the old image back.

## Notes

- Place & Legalize writes everything into `arjita_work/` next to the schematic,
  and generated device primitives into `~/.cache/arjita/primitives`.
- The sky130 PCells in `klayout_custom/python/cells` are the placer's:
  FET/res/cap PCells bring S/D/G/B (PLUS/MINUS) to met1 with pin labels by
  default (`route_to_m1`, `label_pins` parameters).
- KLayout macros and PCells reach a home through the entrypoint's one-time copy
  of `klayout_custom` into `~/.klayout`. A home restored from a snapshot made
  with the plain image keeps its old `~/.klayout`; copy them in by hand:
  `cp -r /cad/share/pdk/sky130B/libs.tech/klayout_custom/{python,pymacros} ~/.klayout/`
- No Gurobi: legalization uses HiGHS (scipy).
- Only what the menus run is installed. matplotlib, plotly and python-mip are
  not: they serve options of the placer's own command line (the top
  `README.md`, "Requirements").
