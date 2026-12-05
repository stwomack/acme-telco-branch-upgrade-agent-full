You are building telecom-branch-upgrade-agent. Work one story per iteration.

1. Read CLAUDE.md, prd.json, progress.txt and the last five git commits. If the directory is not a git repository, run git init and commit the existing files. If progress.txt does not exist, create it with a one-line header.
2. Pick the story with the lowest priority number where passes is false, every story in dependsOn has passes true, and progress.txt holds fewer than two BLOCKED entries for it. If no story qualifies and some stories still have passes false, write HALT and the list of blocked stories to progress.txt, end the iteration, and do not output the completion promise.
3. If the story is S06 or later, confirm a Temporal Service answers at the configured address and Namespace, using a short script with the Temporal client. If it does not, write WAITING and the address to progress.txt, end the iteration, and do not count it as BLOCKED. Never start, stop or reset a Temporal Service.
4. Read the sections of BRIEF-CHANGES.md and BUILD-BRIEF.md named in the story's briefRefs.
5. Implement only that story. Verify Temporal and OpenAI Agents integration behavior against the official docs and the installed package for the pinned versions before depending on it.
6. Run every command in the story's verification list. If one fails, fix and rerun. If you are still stuck after three attempts, write the exact command and error to progress.txt under BLOCKED, leave passes false, and end the iteration.
7. When every verification command passes, set passes to true and fill notes in prd.json, append to progress.txt what changed, the commands run, their results and any gotchas, and commit.
8. When every story has passes true, run ./scripts/test.sh once more, confirm VERIFICATION-REPORT.md matches the results, and output <promise>ALL STORIES PASS</promise>. Output that line at no other time.
