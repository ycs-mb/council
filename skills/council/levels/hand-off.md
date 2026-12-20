# Hand-off

A guest makes something and you check it. Read [../SKILL.md](../SKILL.md) first; its rules apply here. `SCRIPTS` is the `scripts` folder of this installed skill.

Three shapes:

- **Own version:** the guest makes its own take on the same thing you are making, to compare (a design, a logo, a script, a piece of copy).
- **Build from a spec:** the guest implements a plan and you review the diff. When the spec is a plan file and the build happens in a git checkout, prefer the plan-bound path in [the build reference](../references/build.md): it requires a clean checkout, carries the approved plan and the proof command, and feeds a full inspection of every changed file. Use this page's free-form path for everything else.
- **Split:** you and a guest each build a different part at the same time.

## Where the guest may write, and when to ask the user

| Where | Ask the user first? |
|---|---|
| A folder of its own outside the project (`--write auto`), standard setup | No. Its file tools cannot write into the project, and it has no shell outside a sandbox. |
| The same, with the user's own setup or a shell turned on | Only if the user already chose that setup. Its connectors act wherever they act, and for `gemini` and `claude` the shell is not held to the folder; say so in your one-line notice. |
| A staging folder made for it | No, if making that folder is within what the user already asked for. |
| A council worktree (`--write worktree`) | No, if building is within what the user asked for: it sits outside the project on its own branch. |
| The project's working tree itself | Yes, every time, naming the folder. |

**Putting a guest's work into the project is a second, separate step, and the user approves it**: after your checks, show what would go in and get a yes before you copy or merge. The one exception is when the user already said to put it in without asking ("have Codex build it and merge it"); then your checks passing is enough. Either way, nothing is committed except under the user's existing instructions about commits.

Per seat:

- `codex` can be held to one folder anywhere, including inside the project. `claude` can too in a `standard` or `locked` round; with the user's own setup on, its folder is where it works but not a hard wall (see its card).
- `gemini` can only be held to a folder outside every project. Use `--write auto` and copy the results in yourself. `--write worktree` is refused for it until its worktree behaviour has been verified (a worktree's git folder lives inside the main repository). Letting it write in place (`--allow project-writes`) means it can write anywhere in that project, and needs the user's OK.

Shell: `codex` runs commands inside its sandbox, held to the write folder, with network and temp folders, so it can install, build and test as it goes. That makes it the seat for a build that has to compile or run tests. `gemini` and `claude` have no shell in a standard round; run builds and tests yourself and paste the output into the next round. Turning a shell on for either (`--allow shell`, or the user's own setup) means it is not held to the write folder: Antigravity's sandbox can be stepped around, and Claude's shell is not sandboxed at all.

In a write round, check the run's `writable_area` against what you meant to allow.

**Three setups** are available. Check `guest_setup` in the result. The default `standard` setup gives a builder its usual file tools with connectors off. The `own` setup includes the user's connectors, MCP servers, skills and helper agents. Enable it only through a saved user choice or with `--own` for one round the user authorized. The `locked` setup (`--locked`) limits access to file tools and Codex's sandboxed shell. A connector can act outside the folder.

## Before the guest starts

1. **Record the starting state:** the commit, and `git status` if there are uncommitted changes. Never stash, discard or overwrite the user's uncommitted work to get a clean tree.
2. **Make sure the guest's folder holds what it needs to build on.** A fresh worktree has the last commit and none of the uncommitted changes (`--with-uncommitted` replays the project's staged, modified, deleted and untracked files onto it, plus symlinks that are relative and stay inside the worktree and away from `.git` (absolute or escaping links are not copied), leaves ignored files behind, and lists anything it skipped under `worktree.skipped`; say in the brief what it starts from); an `auto` folder is empty and is only created when the round starts. If the guest must start from existing files, make the staging folder yourself first, put the files in (the base commit plus any uncommitted work the build depends on), and pass that folder to `--write`. For `gemini`, make it outside every project, for example under `~/.council/out/`. Say in the brief exactly what the guest is starting from. A guest that builds against stale input produces work that does not fit.
3. **Decide who owns which paths.** For a split, write it down in the brief: the guest's folder, and everything else is yours. Do not edit the guest's files while it works, and do not let two writers touch the same file.
4. **Write the brief.** For a build it needs:
   - the goal and the plan (path to `PLAN.md` or the spec, pasted or readable);
   - the paths that matter and the patterns to follow;
   - what is out of scope;
   - what to deliver and where;
   - how success is checked: the exact command or the exact thing you will look at;
   - "do not commit, push, install global software, or touch anything outside your folder";
   - "finish with what you made, what you did not finish, and anything you were unsure about".
5. **Tell the user in one line** who is building what, and where.

## Run it

```
python SCRIPTS/ask.py <seat> --brief <brief> --cwd <project> --write <folder, auto or worktree>
```

`--write worktree` needs `--cwd` to be the repository root. It makes a git worktree under `~/.council/worktrees/` on a `council/<agent>/<label>-<id>` branch and reports it as `worktree` in the result; a follow-up round on the same run folder reuses it. Two builds can run at the same time, each in its own worktree. A round that would write into a tree another council round is writing into right now is refused, but only for rounds it can see: other `ask.py` rounds whose run folder is under `~/.council/runs/` from today or yesterday and whose process is still alive (plus the folder each has claimed in `writing.json`), and `runner.py build` while it runs. It cannot see you or the host editing the same files, a CLI someone started by hand, or a round using a `--run-dir` outside that folder; use a worktree for the second writer.

If the round is refused after the worktree was made but before the guest ran, the worktree and its branch are removed again (plain `git worktree remove` and `git branch -d`, no force). One made with `--with-uncommitted` holds the copied files, so git refuses to remove it; the error then names the path it kept, and `runner.py worktrees --repo <project>` lists it.

Run it in the background. Builds take longer than reviews; raise `--timeout` (seconds) for a large one. While it runs, do your own part, or for an own-version Ask, your own version.

## When it comes back

1. **`ok: false` is a failed build.** Read the error and the guest's last message, tell the user, and decide together. A timed-out guest may have left half-written files in its folder: look before you reuse it.
2. **If it built in a council worktree, check its integrity first.** The guest could write anywhere in it, including `.git`, and git obeys that file: a rewritten one can make an innocent `git status` run a command of the guest's. Before any git command inside the worktree, confirm `<worktree>/.git` is a plain file whose only line is `gitdir: <project>/.git/worktrees/<id>` (`runner.py worktrees --repo <project>` shows `tampered: true` when it is not). If it was changed, do not run git there; read the files directly and tell the user. When it is intact, review with these (the `admin` path is in the `runner.py worktrees` listing; `<base>` is the worktree's `base` commit), never from inside the folder:

   ```
   git -C <project> --git-dir=<admin> --work-tree=<worktree> --attr-source=<base> -c core.fsmonitor=false -c core.hooksPath=/dev/null -c core.attributesFile=/dev/null status --untracked-files=all
   git -C <project> --git-dir=<admin> --work-tree=<worktree> --attr-source=<base> -c core.fsmonitor=false -c core.hooksPath=/dev/null -c core.attributesFile=/dev/null diff --no-ext-diff --no-textconv <base>
   ```

   `--attr-source` needs git 2.40 or newer (leave it out on an older git); it makes git read `.gitattributes` from the committed tree, so a file the guest wrote cannot pick one of your configured filters. The other options switch off the fsmonitor, hooks and global attributes file the guest could otherwise aim at its own command, and the two diff options stop external diff and text-conversion programs from running. **Read everything it made.** For code, the full diff against the starting state, and the new files too: `git diff` alone leaves out files that are not yet tracked, so list them with `git status` and read them. For assets, open them. The guest's own summary of its work is a claim, not a result.
3. **Run the check yourself**: the tests, the build, the render, whatever the brief named.
4. **If fixes are needed,** write a short fix brief and continue the same run folder with the same `--write`. **Cap: 2 fix rounds.** After that, finish the remaining fixes yourself and say so.
5. **Putting it into the project is yours to do, after the user's yes** (see the rule near the top). Copy only the files you reviewed, by name, not the folder wholesale; a staging folder can hold leftovers, links and things you never looked at. Before each copy, resolve the real path of the source and of the destination and confirm the source is truly inside the staging folder and the destination truly inside the project: a link or junction can point elsewhere. Check too that the places you are copying to have not changed since the starting state you recorded. The guest never commits or pushes.

   For a council worktree the guest has committed nothing, so its branch still points at the base commit and the changes sit uncommitted in the folder. After the integrity check above, you commit them on the council branch (with the same hardened options as above: `git -C <project> --git-dir=<admin> --work-tree=<worktree> --attr-source=<base> -c core.fsmonitor=false -c core.hooksPath=/dev/null -c core.attributesFile=/dev/null add -A`, then commit the same way, within the user's own rules about commits; your own hooks do not run, so run any you rely on from the project after the merge), and only then merge it (`git merge --no-ff <branch>`) or cherry-pick from the project root, after the user's yes. Never run a commit or a hook-triggering git command inside a worktree that failed the check. Afterwards offer `python SCRIPTS/runner.py worktrees --repo <project> --prune`, which only lists what it would remove (worktrees council made whose branch is merged, with no uncommitted, untracked or ignored files, that are not locked or tampered with, and that no round is writing in) and, under `skipped`, what it left alone and why; run it again with `--yes` only after the user confirms that list.

## The check by another family

Whoever made a thing should not be the only one to check it. For a build that matters:

- If a guest built it, you check it (above). To have a different seat check it with the runner, pass `--builder <the agent that built it>` (not the host): `runner.py inspect --builder <agent that built> --inspector <other agent> --repo <project> --plan <plan> --base <commit the worktree started from>`. The worktree records who built in it, so with `--base` at that commit the runner refuses an inspector of the same family, and uses the recorded builder when you leave `--builder` out; the host is never assumed to be the builder of a hand-off build.
- If you built it, a guest checks it: a fresh read-only conversation, not the one that reviewed the plan, given the plan, the base commit and the diff, and asked for findings with file and line. For each finding, fix it or reject it with a reason. One re-check after fixes, then stop.
- If you planned it and one guest built it, the best checker is a third family, which has seen neither. This is the default in the Loop when three seats are set up. Outside the Loop, a second guest still needs the user's word; suggest it in one line.
- A checker always starts a fresh conversation. If its family has already taken part (as plan reviewer, say), tell the user it is not a cold read.

Log the findings and what you did with each beside the build's other records.

## Own versions, side by side

When both of you made a version of the same thing:

- finish yours before you open the guest's;
- show both to the user in the same form (same size, same order of information), labelled by who made each;
- say what each does differently and where each is weaker, including yours;
- give your pick and the reason, and leave the choice with the user. Do not merge the two into a blend unless the user asks for one.

## How to report the end

Say exactly one of these, then the details:

- **Done and checked:** what was built, what you ran, that it passed.
- **Done with gaps:** what works, what does not, what you finished yourself.
- **Needs a new plan:** the build showed the plan was wrong somewhere. Say where, and stop.
- **Failed:** what happened and what state things are in.
