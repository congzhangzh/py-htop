# A check of the demo pipeline on today's headless frame (the interactive app is not wired yet).
# Re-record with:  docs/record-demo.sh docs/demo-screen.tape [--check DIR]
Output demo-screen.v2.gif
Set Shell bash
Set FontSize 16
Set Width 1240
Set Height 700
Set Padding 16
Set TypingSpeed 45ms
Set Theme "Builtin Dark"

Hide
Type "clear"
Enter
Sleep 300ms
Show

Type "py-htop --version"
Enter
Sleep 1s
Type "py-htop --screen 118x30"
Enter
Sleep 4s
Screenshot demo-screen.v2.png
Sleep 300ms
