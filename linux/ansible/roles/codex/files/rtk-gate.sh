#!/usr/bin/bash
# RTK recognizes the standard hook invocation. The Python gate checks each command.
if [[ $# != 2 || $1 != hook || $2 != codex ]]; then
    exit 2
fi
user_dir=${0%/.codex/hooks/gate/rtk}
if [[ $user_dir == "$0" || $user_dir != /* ]]; then
    exit 2
fi
exec /usr/bin/python3 -S "$user_dir/.codex/hooks/pretool-rtk.py" "$user_dir/.local/bin/rtk"
