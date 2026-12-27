#!/usr/bin/env bash
# Geänderte Datendateien committen und pushen.
# Aufruf: bash scripts/save_data.sh "Commit-Text" datei|ordner ...
# Hat ein anderer Ablauf inzwischen gepusht, werden unsere geänderten Dateien vollständig auf den
# neuen Stand gelegt (kein zeilenweises Mischen von JSON). Klappt es nicht, schlägt der Lauf sichtbar fehl.
set -u
main() {
  local msg=$1; shift
  git config user.name "github-actions[bot]"
  git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
  local f i tmp branch changed=()
  branch=$(git rev-parse --abbrev-ref HEAD)
  for f in "$@"; do if [ -e "$f" ]; then git add -- "$f"; fi; done
  mapfile -d '' -t changed < <(git diff --cached --name-only --diff-filter=AM -z)
  if [ ${#changed[@]} -eq 0 ]; then echo "Keine Änderungen."; return 0; fi
  tmp=$(mktemp -d)
  cp --parents -- "${changed[@]}" "$tmp"/
  for i in 1 2 3 4 5; do
    if git diff --cached --quiet; then echo "Stand ist schon gespeichert."; return 0; fi
    git commit -q -m "$msg" || return 1
    if git push -q origin "HEAD:$branch"; then echo "Gespeichert (${#changed[@]} Dateien)."; return 0; fi
    echo "Push abgelehnt – übernehme den neuen Stand und versuche es erneut ($i)"
    sleep $((i * 2))
    git fetch -q origin "$branch" && git reset -q --hard FETCH_HEAD || return 1
    cp -r "$tmp"/. .
    git add -- "${changed[@]}"
  done
  echo "::error::Daten konnten nicht gespeichert werden"
  return 1
}
main "$@"; exit $?
