v {xschem version=3.4.8RC file_version=1.3}
G {}
K {}
V {}
S {}
F {}
E {}
N 0 -170 0 -110 {lab=OUT}
N -10 -200 40 -200 {lab=VDD}
N 40 -250 40 -200 {lab=VDD}
N 0 -250 40 -250 {lab=VDD}
N 0 -280 0 -230 {lab=VDD}
N 0 -50 0 10 {lab=VSS}
N 0 -80 40 -80 {lab=VSS}
N 40 -80 40 -30 {lab=VSS}
N 0 -30 40 -30 {lab=VSS}
N -70 -200 -40 -200 {lab=IN}
N -70 -200 -70 -80 {lab=IN}
N -70 -80 -40 -80 {lab=IN}
N -140 -140 -70 -140 {lab=IN}
N 0 -140 100 -140 {lab=OUT}
C {iopin.sym} 0 -280 1 1 {name=p1 lab=VDD}
C {iopin.sym} 0 10 3 1 {name=p2 lab=VSS}
C {ipin.sym} -140 -140 0 0 {name=p3 lab=IN}
C {opin.sym} 100 -140 0 0 {name=p4 lab=OUT}
C {sky130_fd_pr/pfet_01v8.sym} -20 -200 0 0 {name=MP
W=2
L=0.15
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
symm=V1:inv1}
C {sky130_fd_pr/nfet_01v8.sym} -20 -80 0 0 {name=MN
W=1
L=0.15
nf=2
mult=2
ad="'int((nf+1)/2) * W/nf * 0.29'"
pd="'2*int((nf+1)/2) * (W/nf + 0.29)'"
as="'int((nf+2)/2) * W/nf * 0.29'"
ps="'2*int((nf+2)/2) * (W/nf + 0.29)'"
nrd="'0.29 / W'" nrs="'0.29 / W'"
sa=0 sb=0 sd=0
model=nfet_01v8
spiceprefix=X
symm=V1:inv2}
