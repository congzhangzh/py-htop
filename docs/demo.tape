# The README's demo: the list, sorting, the tree, a search, an operation refused with its reason,
# the debug overlay. Recorded in a box (docs/record-demo.sh: demo@demo-box, a made-up workload),
# so nothing of the recording machine shows. Re-record with:  docs/record-demo.sh docs/demo.tape
Output demo.v1.gif
Set Shell bash
Set FontSize 16
Set Width 1240
Set Height 700
Set Padding 16
Set TypingSpeed 60ms
Set Theme "Builtin Dark"

Hide
Type "clear"
Enter
Sleep 300ms
Show

Type "py-htop"
Sleep 300ms
Enter
Sleep 3s

# sort by CPU, then by memory
Type "P"
Sleep 2.5s
Type "M"
Sleep 2.5s

# the tree
Type "t"
Sleep 3s
Type "t"
Sleep 1s

# find root's backup agent and ask it to end: refused, with the reason
Type "/"
Sleep 500ms
Type "backup"
Sleep 800ms
Enter
Sleep 1.2s
Type "k"
Sleep 1.5s
Enter
Sleep 3s
Screenshot demo.v1.png

# the debug overlay: what a refresh costs
Type "D"
Sleep 4s
Type "D"
Sleep 800ms
Type "q"
Sleep 800ms
