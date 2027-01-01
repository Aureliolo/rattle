#!/usr/bin/env bash
# Checks the Rattle logic, the reference front end's proofs and the compiler backend's proofs with
# antt, then has the proved kernel (antt-core) check what antt wrote into its cache. A text that
# antt admits and the proved kernel refuses fails the step.
#
# Usage, from the root of the repository: recheck_proved.sh ANTT ANTT_CORE
# rattle/reference/mounts must be as the repository has them, and x86-model must be there.
set -euo pipefail
antt=$(realpath "$1") core=$(realpath "$2")
[ -d rattle/logic ] && [ -d x86-model ] || { echo "run this at the root of the repository" >&2; exit 2; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export ANTT_CACHE_DIR=$work/cache

cd rattle
# The model's table of system calls, which the logic imports: the same files that Bazel makes.
eval "$(sed -n '/^model_header() {/,/^# Lists the libraries/p' bootstrap/steps.sh | sed '$d')"
rm -rf build/call-table
X86_MODEL=$PWD/../x86-model write_call_table build/call-table/src
(cd reference && bash ../bootstrap/mounts/generate.sh)

libraries() { # every library under $1 but the table's stub, as antt takes it
  find "$1" -name antt-project.json -not -path 'logic/linux/table/*' | sort | while read -r project; do
    folder=${project%/*}
    if [ -d "$folder/src" ]; then echo "$folder/src"; else echo "$folder"; fi
  done
}
checked=0
for library in $(libraries logic) reference bootstrap/proof reference/stage0/src $(libraries compiler/backend); do
  "$antt" check "$library" > "$work/check.log" 2>&1 || { tail -n 40 "$work/check.log"; echo "antt refused $library" >&2; exit 1; }
  checked=$((checked + 1))
done
echo "antt checked $checked libraries"
[ "$checked" -ge 90 ] || { echo "only $checked libraries were found" >&2; exit 1; }

recheck() { # the proved kernel over the folder $1
  "$core" --kernel proved --arena-nodes 4000000000 --allow-native-ext nat,char,string \
    --allow-axioms Prim.Axiom.lem,Prim.Axiom.ac "$1" > "$work/core.log" 2>&1
}
recheck "$ANTT_CACHE_DIR" || { tail -n 40 "$work/core.log"; echo "the proved kernel refused what antt admitted" >&2; exit 1; }
grep -E 'modules checked|^checked:|^passed' "$work/core.log"

# A control: the same kernel over a cache with one damaged file must refuse it. Without this, a run
# that read nothing would pass.
file=$(find "$ANTT_CACHE_DIR" -path "$ANTT_CACHE_DIR/records" -prune -o -name '*.oantt' -print -quit)
printf '\377\377\377\377\377\377\377\377' | dd of="$file" bs=1 seek=$(($(stat -c %s "$file") / 2)) conv=notrunc status=none
if recheck "$ANTT_CACHE_DIR"; then echo "the proved kernel passed a damaged cache" >&2; exit 1; fi
echo "a damaged file was refused"
