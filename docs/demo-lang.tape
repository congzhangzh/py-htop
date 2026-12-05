# py-htop speaks the user's language: the same box in Chinese, Japanese and French.
# Recorded in a box (docs/record-demo.sh). Re-record with:  docs/record-demo.sh docs/demo-lang.tape
Output demo-lang.v1.gif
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

Type "py-htop --lang zh"
Enter
Sleep 3.5s
Screenshot demo-lang.v1.png
Type "q"
Sleep 600ms
Type "py-htop --lang ja"
Enter
Sleep 3.5s
Type "q"
Sleep 600ms
Type "py-htop --lang fr"
Enter
Sleep 3.5s
Type "q"
Sleep 600ms
