# AGENTS.md

Read [CLAUDE.md](CLAUDE.md) for project conventions and live-test safety rules.

## Interactive PR review

For material claims about correctness, integration, or safety, especially in
public PRs, use Contrarian to try to disprove the claim at the exact commit SHA
under review. Keep the check bounded to benign manual review using source or
offline fixtures. In Codex, use the `contrarian:contrarian` skill. In Claude
Code, invoke `/contrarian:contrarian` with the scoped target.

If the skill is unavailable, say so and run an independent, bounded check.
Record the SHA, how to reproduce each countercheck, its result, and what it
leaves untested. Follow existing checks, approval requirements, and holds.
