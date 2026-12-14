Hide
Type "source ~/github.com/dmarticus/remarkable/demo/setup.sh" Enter
Sleep 500ms
Show

Type "# notebooks on my reMarkable (plugged in over USB)" Sleep 400ms Enter
Type "remarkable-sync list" Sleep 300ms Enter
Wait+Screen /\n❯\s*$/
Sleep 2s

Type "# opt one in: each page is drawn and transcribed by Claude" Sleep 400ms Enter
Type "remarkable-sync include Scratchpad" Sleep 300ms Enter
Wait+Screen@60s /transcribed.*\n❯\s*$/
Sleep 2s

Type "cat notes/Scratchpad/page-002.md" Sleep 300ms Enter
Wait+Screen /\n❯\s*$/
Sleep 4s

Type "# now any agent can use my handwriting as context" Sleep 400ms Enter
Type `claude -p "What have I been wondering about? One sentence."` Sleep 300ms Enter
Hide
Wait+Screen@90s /\n❯\s*$/
Show
Sleep 6s
