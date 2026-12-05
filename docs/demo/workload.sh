#!/bin/bash
# PID 1 of the demo box: a made-up workload for py-htop to show. root keeps two processes of its
# own (so an operation on them is refused to `demo`, with its reason); the rest run as `demo`.
B=/opt/demo/bin
as_demo() { setpriv --reuid=demo --regid=demo --init-groups "$@" & }
$B/backup-agent infinity &                              # root's
$B/python3 /opt/demo/worker.py --load 0.05 --mem 24 &   # root's, nearly idle
as_demo $B/数据处理 /opt/demo/worker.py --load 0.35 --mem 180
as_demo $B/テスト /opt/demo/worker.py --load 0.10 --mem 40
as_demo $B/python3 /opt/demo/worker.py --load 0.70 --mem 96 --threads 3
as_demo $B/éditeur infinity
as_demo bash -c 'sleep infinity & sleep infinity & while sleep 3; do :; done'   # a small tree
as_demo nice -n 10 $B/python3 /opt/demo/worker.py --load 0.20 --mem 12
exec sleep infinity
