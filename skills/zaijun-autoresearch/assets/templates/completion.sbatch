#!/bin/sh
#SBATCH --cpus-per-task=1
#SBATCH --time=00:02:00

# Add the project's CPU partition/account settings before use.
# Use the project's Python. Arguments: completion.py, submission.json, optional notify options.
completion=$1
receipt=$2
shift 2
python3 "$completion" collect "$receipt" || exit $?
if [ "$#" -gt 0 ]; then
    exec python3 "$completion" notify "$receipt" "$@"
fi
