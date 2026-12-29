# git-helpers — aliases + custom functions, auto-loaded from conf.d/
# Loads BEFORE config.fish, so the AI-agent block in config.fish can erase
# the interactive functions below when running under Claude/Cursor/Codex.
# Interactive only: conf.d is sourced by `ssh host cmd` and scripts too, and
# they have no business seeing `g` or a `read -P` prompt.
if status is-interactive
    # Simple aliases — short verbs for common ops
    alias g='git'
    alias gd='git diff'
    alias gpsh='git push'                                       # saving 4 chars, definitely worth it
    alias gpll='git pull'
    alias gcom='git commit'
    alias gfix='git commit --amend'                             # smaller amend
    alias gcar='git commit --amend --reset-author --no-edit'    # refresh author/timestamp on last commit
    alias gundo='git reset --soft HEAD~1'                       # undo last commit, keep changes

    # Destructive — wrapped with confirmation so a stray paste doesn't ruin your evening
    function gfuck --description "Hard reset HEAD~1 (discards last commit AND working changes)"
        read -P "Discard last commit AND its working changes? Type 'y': " ans
        test "$ans" = y; or return 1
        git reset --hard HEAD~1
    end

    function gpshf --description "git push --force (with confirmation)"
        set -l branch (git rev-parse --abbrev-ref HEAD 2>/dev/null)
        test -z "$branch"; and echo "not in a git repo"; and return 1
        read -P "Force-push '$branch' to its upstream? Type 'y': " ans
        test "$ans" = y; or return 1
        git push --force
    end

    # gbr updates its base first. gswitch leaves main and master as they are.
    function __git_update_branch --argument-names target new_branch
        if test "$target" != "$(git branch --show-current)"
            git switch -- "$target"; or return 1
        end
        if test -n "$new_branch"; or not contains -- "$target" master main
            git pull --rebase -- origin "$target"; or return 1
        end
        if test -n "$new_branch"
            git switch -c "$new_branch"; or return 1
            # An empty expected value allows only creation, even if another
            # client created this branch after our local check.
            set -l ref "refs/heads/$new_branch"
            git push --set-upstream --force-with-lease="$ref:" origin "$ref:$ref"; or return 1
        end
        return 0
    end

    function __git_switch_with_stash --argument-names target new_branch
        # A successful stash push can be a no-op. Another worktree can also
        # add an entry while we save, so identify ours by a unique message.
        set -l marker "$fish_pid-"(random)
        set -l before (git rev-parse --quiet --verify refs/stash)
        git stash push --quiet --include-untracked -m "auto-stash before switching to $target ($marker)"
        or return 1
        set -l saved (git rev-parse --quiet --verify refs/stash)
        if test "$saved" = "$before"
            set saved ''
        else if not string match --quiet -- "* ($marker)" "$(git log -1 --format=%s "$saved")"
            echo "Stash list changed during save. Check git stash list before switching." >&2
            return 1
        end

        if not __git_update_branch "$target" "$new_branch"
            # During a rebase HEAD is detached. Git's status names the branch
            # being rebased and explains how to continue or abort.
            git --no-pager status >&2
            if test -n "$saved"
                echo "Changes kept in stash. On the intended branch, restore with: git stash apply --index $saved" >&2
            end
            return 1
        end

        test -n "$saved"; or return 0
        git stash apply --index --quiet "$saved"
        or begin
            echo "Could not fully restore your changes. Stash $saved was kept." >&2
            return 1
        end
        # The stash stack is shared with other worktrees. Drop only our entry.
        if test "$saved" = "$(git rev-parse --quiet --verify refs/stash)"
            git stash drop --quiet 'stash@{0}'; or return 1
        else
            echo "Changes restored. Stash list changed, keeping $saved." >&2
        end
    end

    function gbr --description "Create and checkout a new branch with useful functionality"
        set -l source_branch "master"

        argparse --name=gbr 'h/help' 'l/list' 'b/base=' -- $argv
        or return

        if set -q _flag_help
            echo "Usage: gbr [-b/--base BASE_BRANCH] BRANCH_NAME"
            echo "Creates a new branch with useful functionality"
            echo ""
            echo "Options:"
            echo "  -h/--help          Show this help message"
            echo "  -l/--list          List available branch types"
            echo "  -b/--base BRANCH   Specify base branch (defaults to master, obviously)"
            echo ""
            echo "Examples:"
            echo "  gbr add-login-page"
            echo "  gbr -b production critical-error"
            return 0
        end

        # Set base branch
        if set -q _flag_base
            set source_branch $_flag_base
        end

        if test (count $argv) -ne 1
            echo "Usage: gbr [-b BASE_BRANCH] BRANCH_NAME" >&2
            return 1
        end
        set -l branch_name (git check-ref-format --branch "$argv[1]")
        or return 1
        if git show-ref --verify --quiet "refs/heads/$branch_name"
            echo "Branch '$branch_name' already exists." >&2
            return 1
        end
        # Check origin before touching the worktree, including the case
        # where the remote already points at the commit we would push.
        git ls-remote --exit-code --heads origin "refs/heads/$branch_name" >/dev/null
        switch $status
            case 0
                echo "Branch '$branch_name' already exists on origin." >&2
                return 1
            case 2
                # No matching remote ref.
            case '*'
                return 1
        end

        __git_switch_with_stash "$source_branch" "$branch_name"; or return 1
        echo "🎉 Successfully created and checked out $branch_name based on $source_branch."
    end

    function gswitch --description "Switch branches without losing your mind or your changes"
        argparse --name=gswitch 'h/help' 'l/list' -- $argv
        or return

        if set -q _flag_help
            echo "gswitch [branch_name]"
            echo ""
            echo "Options:"
            echo "  -h/--help    Show this explanation"
            echo "  -l/--list    List available branches"
            echo ""
            echo "Examples (because apparently we need those):"
            echo "  gswitch feature-login"
            echo "  gswitch master"
            return 0
        end

        if set -q _flag_list
            echo "Here are all your branches:"
            git branch --sort=-committerdate | string replace --regex '^\*?\s*' ''
            return 0
        end

        if test (count $argv) -eq 0
            echo "You want to switch branches but don't tell which one?"
            echo "Try 'gswitch --list'."
            return 1
        end

        set -l target_branch $argv[1]

        # Check if the branch exists
        if not git show-ref --verify --quiet refs/heads/$target_branch
            echo "Branch '$target_branch' doesn't exist."
            echo "Here's what you actually have:"
            git branch --sort=-committerdate | string replace --regex '^\*?\s*' ''
            return 1
        end

        # Check if we're already on the target branch
        if test "$(git branch --show-current)" = "$target_branch"
            echo "You're already on '$target_branch'. Task failed successfully?"
            return 0
        end

        __git_switch_with_stash "$target_branch"; or return 1
        echo "You're on '$target_branch' now."
    end
end
