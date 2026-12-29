#!/usr/bin/env bash

# Set strict mode because we're not savages
set -euo pipefail
IFS=$'\n\t'

# Constants - uppercase by convention
readonly VALID_PLAYBOOKS=("arch-core" "arch-desktop" "arch-home")
readonly INVENTORY_FILE="inventory.ini"
readonly REQUIREMENTS_FILE="roles/requirements.yml"
readonly SUDO_POLICY="etc/sudoers.d/10-timestamp-global"
readonly COLLECTIONS_MAX_AGE=$((7 * 24 * 60 * 60))
sudo_refresh_pid=""

# Colors for better output
readonly GREEN=$'\033[0;32m'
readonly RED=$'\033[0;31m'
readonly YELLOW=$'\033[0;33m'
readonly BLUE=$'\033[0;34m'
readonly NC=$'\033[0m' # No Color

# --- Error Handling: with a hint of theatrical flair ---
die() {
    local msg="$1"
    local code="${2:-1}" # Default to 1 if not provided
    printf '%sFATAL: %s%s\n' "$RED" "$msg" "$NC" >&2
    exit "$code"
}

# Function to display usage
show_usage() {
    cat <<EOF
Usage: $(basename "$0") <playbook> [--corporate] [--claude] [--upgrade-collections]
Available playbooks: ${VALID_PLAYBOOKS[*]}
  --corporate  Apply corporate Codex integrations (requires private inputs).
  --claude     Install and configure Claude Code and ccodex.
  --upgrade-collections  Check Galaxy for collection updates now.
EOF
    exit 1
}

# Optional roles share the same normal playbook flow and can be combined.
[[ $# -lt 1 ]] && show_usage
ansible_options=()
corporate_enabled=0
claude_enabled=0
upgrade_collections=0
for option in "${@:2}"; do
    case "$option" in
        --corporate)
            [[ $corporate_enabled -eq 0 ]] || die "Duplicate option: $option"
            corporate_enabled=1
            ansible_options+=(--extra-vars '{"codex_corporate_enabled":true}')
            ;;
        --claude)
            [[ $claude_enabled -eq 0 ]] || die "Duplicate option: $option"
            claude_enabled=1
            ansible_options+=(--extra-vars '{"claude_enabled":true}')
            ;;
        --upgrade-collections)
            [[ $upgrade_collections -eq 0 ]] || die "Duplicate option: $option"
            upgrade_collections=1
            ;;
        *) die "Unknown option: $option" ;;
    esac
done
readonly -a ansible_options

# Validate playbook argument using array
playbook_valid=0
for valid_playbook in "${VALID_PLAYBOOKS[@]}"; do
    if [[ "$1" == "$valid_playbook" ]]; then
        playbook_valid=1
        break
    fi
done

[[ $playbook_valid -eq 0 ]] && die "Invalid playbook specified: $1"

if [[ $1 != arch-core ]]; then
    kernel_release=$(uname -r)
    [[ ${kernel_release,,} != *microsoft* ]] || die "$1 requires native Linux or a VM. Use arch-core under WSL."
fi

# Set the PLAYBOOK variable
readonly PLAYBOOK_FILE="$1.yml"

# Function to check if files exist
check_files_exist() {
    local file
    for file in "$@"; do
        [[ -f "$file" ]] || die "File not found: $file"
    done
}

# Function to check command availability
check_command() {
    command -v "$1" >/dev/null 2>&1 || die "$1 is not installed"
}

install_requirements() (
    local cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}/computerConfiguration/ansible-galaxy"
    local stamp="" lock_fd requirements_hash last_upgrade now
    local -a install=(ansible-galaxy collection install -r "$REQUIREMENTS_FILE" --upgrade)

    # Release the lock at the end of this subshell, before the playbook starts.
    if mkdir -p -- "$cache_dir" && { exec {lock_fd}>"$cache_dir/lock"; } && flock "$lock_fd"; then
        stamp="$cache_dir/last-upgrade"
        requirements_hash=$(sha256sum < "$REQUIREMENTS_FILE")
        # Offline + upgrade runs the local resolver, including transitive dependencies.
        if (( ! upgrade_collections )) && [[ -f "$stamp" && $(< "$stamp") == "$requirements_hash" ]] \
            && last_upgrade=$(stat -c %Y -- "$stamp") && now=$(date +%s) \
            && (( now >= last_upgrade && now - last_upgrade < COLLECTIONS_MAX_AGE )) \
            && "${install[@]}" --offline >/dev/null 2>&1; then
            printf '%sUsing installed Ansible collections%s\n' "$BLUE" "$NC"
            return
        fi
    fi

    printf '%sChecking Galaxy for collection updates...%s\n' "$BLUE" "$NC"
    if "${install[@]}"; then
        if [[ -n "$stamp" ]]; then
            printf '%s\n' "$requirements_hash" > "$stamp" \
                || printf '%sCould not save the Galaxy upgrade cache%s\n' "$YELLOW" "$NC" >&2
        fi
    else
        # Galaxy unreachable: use the installed collections if they satisfy the requirements.
        "${install[@]}" --offline >/dev/null 2>&1 || die "Failed to install Ansible requirements"
        printf '%sGalaxy unreachable, going on with the installed collections%s\n' "$YELLOW" "$NC"
    fi
)

check_platform() {
    local ID
    # shellcheck source=/dev/null
    source /etc/os-release
    case "${ID:-}" in
        arch|cachyos) ;;
        *) die "This playbook requires Arch Linux or CachyOS" ;;
    esac
}

main() {
    check_files_exist "$PLAYBOOK_FILE" "$INVENTORY_FILE" "$REQUIREMENTS_FILE" "$SUDO_POLICY"
    check_platform
    check_command ansible-galaxy
    check_command ansible-playbook
    check_command sudo
    check_command visudo
    # Render the same user-specific policy as Ansible. Validate the exact
    # bytes that will be installed, before obtaining a sudo ticket.
    local policy
    policy=$(sed "s/{{ sudo_ticket_uid }}/$UID/g" "$SUDO_POLICY")
    visudo -cf - <<< "$policy" >/dev/null || die "Invalid sudoers drop-in"
    install_requirements

    # Authenticate up front (fingerprint or password) and keep the sudo
    # ticket alive in the background. Ansible then runs plain `sudo -n`, which
    # never touches PAM -- with pam_fprintd in the sudo stack, every become
    # task would otherwise sit waiting for a finger. Needs the global ticket
    # from etc/sudoers.d/10-timestamp-global, see the comment there.
    sudo -v || die "sudo authentication failed"
    # Bootstrap: the playbook ships this too, but the very first run needs it
    # already in place or every task would fail with "a password is required".
    if ! sudo -n cmp -s -- "/$SUDO_POLICY" - <<< "$policy"; then
        sudo -n install -m 0440 /dev/stdin "/$SUDO_POLICY" <<< "$policy" || die "Failed to install sudoers drop-in"
        # Switching from tty to global creates a different timestamp record.
        # Only that first switch can require another touch.
        sudo -v || die "Could not obtain the new user-wide sudo ticket"
    fi
    ( while sudo -n -v 2>/dev/null; do sleep 60; done ) &
    sudo_refresh_pid=$!

    echo "Running playbook..."
    if ! ansible-playbook -v "$PLAYBOOK_FILE" "${ansible_options[@]}"; then
        die "Playbook execution failed"
    fi

    printf '%sPlaybook executed successfully%s\n' "$GREEN" "$NC"
}

# Trap ctrl-c and call cleanup
trap 'echo "${YELLOW}Exiting...${NC}"; exit 130' INT
trap 'kill "$sudo_refresh_pid" 2>/dev/null || true' EXIT

# Execute main function
main
