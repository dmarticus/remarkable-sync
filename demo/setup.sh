# Sourced (hidden) at the start of each recording. Expects ~/remarkable-demo/data/mirror
# to hold only the notebook(s) to show; everything else is reset so each take is real.
D="$HOME/remarkable-demo"
rm -rf "$D/notes" "$D/data/cache" "$D/data/state.json" "$D/include.txt" "$D/sync.log"
export REMARKABLE_SYNC_HOME="$D"
export PATH="$HOME/github.com/dmarticus/remarkable/.venv/bin:$PATH"
cd "$D"
# Claude Code without your personal settings or CLAUDE.md, given the same one-line note
# the real setup adds to ~/.claude/CLAUDE.md, pointed at the demo folder instead.
NOTE="My handwritten reMarkable notes are synced to $D/notes/. Start at INDEX.md (newest first). Each page has a .md transcription and a .png of the original; open the PNG when a drawing matters or the transcription has [?]."
export ANTHROPIC_API_KEY="$(security find-generic-password -s remarkable-sync -a anthropic -w)"
claude() { command claude --bare --append-system-prompt "$NOTE" --allowedTools Read "$@"; }
PS1='\[\e[1;35m\]❯\[\e[0m\] '
clear
