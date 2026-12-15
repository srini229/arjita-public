v {xschem version=3.4.8RC file_version=1.3}
G {}
K {}
V {}
S {}
F {}
E {}
N -260 0 0 0 {lab=VSS}
N -120 -460 -120 -410 {lab=VDD}
N -180 -380 -120 -380 {lab=VDD}
N -180 -460 -180 -380 {lab=VDD}
N 120 -460 120 -410 {lab=VDD}
N 180 -460 180 -380 {lab=VDD}
N -60 -380 80 -380 {lab=X}
N -60 -380 -60 -320 {lab=X}
N -120 -320 -60 -320 {lab=X}
N -120 -320 -120 -250 {lab=X}
N 120 -300 120 -250 {lab=OUT}
N 120 -300 260 -300 {lab=OUT}
N -260 -220 -160 -220 {lab=INP}
N 160 -220 260 -220 {lab=INN}
N -120 -220 120 -220 {lab=VSS}
N -120 -190 -120 -160 {lab=TAIL}
N 0 -160 120 -160 {lab=TAIL}
N 120 -190 120 -160 {lab=TAIL}
N 0 -160 0 -120 {lab=TAIL}
N 0 -60 0 0 {lab=VSS}
N 0 -90 60 -90 {lab=VSS}
N 60 -90 60 0 {lab=VSS}
N -260 -90 -40 -90 {lab=VB}
N 0 -0 60 0 {lab=VSS}
N 120 -380 180 -380 {lab=VDD}
N -200 -460 -120 -460 {lab=VDD}
N -260 -460 -200 -460 {lab=VDD}
N -120 -460 120 -460 {lab=VDD}
N 120 -460 180 -460 {lab=VDD}
N -80 -380 -60 -380 {lab=X}
N -120 -350 -120 -320 {lab=X}
N 120 -350 120 -300 {lab=OUT}
N -120 -160 0 -160 {lab=TAIL}
C {iopin.sym} -260 -460 0 1 {name=p1 lab=VDD
pwr_grid=1}
C {iopin.sym} -260 0 0 1 {name=p2 lab=VSS
pwr_grid=1}
C {ipin.sym} -260 -220 0 0 {name=p3 lab=INP}
C {ipin.sym} 260 -220 0 1 {name=p4 lab=INN}
C {ipin.sym} -260 -90 0 0 {name=p5 lab=VB}
C {opin.sym} 260 -300 0 0 {name=p6 lab=OUT}
C {sky130_fd_pr/pfet_01v8.sym} -100 -380 0 1 {name=MLD1
W=4
L=0.5
nf=4
mult=1
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=pfet_01v8
spiceprefix=X
symm=V1:load
interleave=cm1
}
C {sky130_fd_pr/pfet_01v8.sym} 100 -380 0 0 {name=MLD2
W=4
L=0.5
nf=4
mult=1
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=pfet_01v8
spiceprefix=X
symm=V1:load
interleave=cm1
}
C {sky130_fd_pr/nfet_01v8.sym} -140 -220 0 0 {name=MIN1
W=4
L=0.5
nf=4
mult=1
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=nfet_01v8
spiceprefix=X
symm=V1:in
interleave=dp1
}
C {sky130_fd_pr/nfet_01v8.sym} 140 -220 0 1 {name=MIN2
W=4
L=0.5
nf=4
mult=1
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=nfet_01v8
spiceprefix=X
symm=V1:in
interleave=dp1
}
C {sky130_fd_pr/nfet_01v8.sym} -20 -90 0 0 {name=MTAIL
W=4
L=0.5
nf=4
mult=1
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=nfet_01v8
spiceprefix=X
symm=V1:tail}
C {lab_pin.sym} -120 -290 0 1 {name=l1 sig_type=std_logic lab=X}
C {lab_wire.sym} 10 -220 0 0 {name=l2 sig_type=std_logic lab=VSS}
C {lab_wire.sym} -50 -160 0 0 {name=l3 sig_type=std_logic lab=TAIL}
