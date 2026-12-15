v {xschem version=3.4.8RC file_version=1.3}
G {}
K {}
V {}
S {}
F {}
E {}
T {Unity-gain LDO: VOUT = VREF.} -220 -510 0 0 0.4 0.4 {}
N -140 -460 580 -460 {lab=VCC}
N -140 -20 580 -20 {lab=VSS}
N 80 -460 80 -410 {lab=VCC}
N 320 -460 320 -410 {lab=VCC}
N 580 -460 580 -410 {lab=VCC}
N 200 -70 200 -20 {lab=VSS}
N 580 -70 580 -20 {lab=VSS}
N 120 -380 280 -380 {lab=VX}
N 200 -380 200 -320 {lab=VX}
N 200 -320 320 -320 {lab=VX}
N 320 -350 320 -250 {lab=VX}
N 80 -350 80 -250 {lab=VEA}
N 80 -190 80 -160 {lab=TAIL}
N 320 -190 320 -160 {lab=TAIL}
N 80 -160 320 -160 {lab=TAIL}
N 200 -160 200 -130 {lab=TAIL}
N -120 -130 -120 -80 {lab=IB}
N -120 -130 -80 -130 {lab=IB}
N -80 -130 -80 -110 {lab=IB}
N -260 -130 -120 -130 {lab=IB}
N 100 -100 160 -100 {lab=IB}
N 480 -100 540 -100 {lab=IB}
N 480 -380 540 -380 {lab=VEA}
N 20 -300 80 -300 {lab=VEA}
N 580 -350 580 -130 {lab=VOUT}
N 360 -220 580 -220 {lab=VOUT}
N 580 -220 700 -220 {lab=VOUT}
N -60 -220 40 -220 {lab=VREF}
N 80 -220 320 -220 {lab=VSS}
N 200 -100 250 -100 {lab=VSS}
N 250 -220 250 -100 {lab=VSS}
N 320 -380 390 -380 {lab=VCC}
N 400 -460 400 -380 {lab=VCC}
N -0 -380 70 -380 {lab=VCC}
N -0 -460 -0 -380 {lab=VCC}
N 580 -380 650 -380 {lab=VCC}
N 650 -460 650 -380 {lab=VCC}
N 580 -460 650 -460 {lab=VCC}
N 250 -100 250 -20 {lab=VSS}
N 70 -380 80 -380 {lab=VCC}
N -80 -80 -20 -80 {lab=VSS}
N 580 -100 640 -100 {lab=VSS}
N 640 -100 640 -20 {lab=VSS}
N 580 -20 640 -20 {lab=VSS}
N 390 -380 400 -380 {lab=VCC}
N -80 -50 -80 -20 {lab=VSS}
N -20 -80 -20 -20 {lab=VSS}
N -80 -130 100 -130 {lab=IB}
N 100 -130 100 -100 {lab=IB}
C {lab_pin.sym} 480 -100 2 1 {name=l_IB_540_-100 sig_type=std_logic lab=IB}
C {lab_pin.sym} 480 -380 2 1 {name=l_VEA_540_-380 sig_type=std_logic lab=VEA}
C {lab_pin.sym} 20 -300 2 1 {name=l_VEA_80_-300 sig_type=std_logic lab=VEA}
C {lab_pin.sym} 320 -320 2 0 {name=l_VX sig_type=std_logic lab=VX}
C {lab_pin.sym} 80 -160 0 1 {name=l_TAIL sig_type=std_logic lab=TAIL}
C {iopin.sym} -140 -460 0 1 {name=p1 lab=VCC
pwr_grid=1}
C {iopin.sym} -140 -20 0 1 {name=p2 lab=VSS
pwr_grid=1}
C {ipin.sym} -260 -130 0 0 {name=p3 lab=IB}
C {ipin.sym} -60 -220 0 0 {name=p4 lab=VREF}
C {opin.sym} 700 -220 0 0 {name=p5 lab=VOUT}
C {sky130_fd_pr/nfet_01v8.sym} -100 -80 0 0 {name=MREF
W=2
L=0.5
nf=2
mult=1
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=nfet_01v8
spiceprefix=X
interleave=cm2
}
C {sky130_fd_pr/nfet_01v8.sym} 180 -100 0 0 {name=MTAIL
W=2
L=0.5
nf=2
mult=4
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=nfet_01v8
spiceprefix=X
interleave=cm2
}
C {sky130_fd_pr/nfet_01v8.sym} 560 -100 0 0 {name=MBLEED
W=2
L=0.5
nf=2
mult=10
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=nfet_01v8
spiceprefix=X
interleave=cm2
}
C {sky130_fd_pr/nfet_01v8.sym} 60 -220 0 0 {name=MN0
W=4
L=0.5
nf=4
mult=2
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=nfet_01v8
spiceprefix=X
interleave=dp1
}
C {sky130_fd_pr/nfet_01v8.sym} 340 -220 0 1 {name=MN1
W=4
L=0.5
nf=4
mult=2
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=nfet_01v8
spiceprefix=X
interleave=dp1
}
C {sky130_fd_pr/pfet_01v8.sym} 100 -380 0 1 {name=MP0
W=4
L=0.5
nf=4
mult=2
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=pfet_01v8
spiceprefix=X
interleave=cm1
}
C {sky130_fd_pr/pfet_01v8.sym} 300 -380 0 0 {name=MP1
W=4
L=0.5
nf=4
mult=2
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=pfet_01v8
spiceprefix=X
interleave=cm1
}
C {sky130_fd_pr/pfet_01v8.sym} 560 -380 0 0 {name=MPASS
W=10
L=0.15
nf=4
mult=40
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=pfet_01v8
spiceprefix=X
}
