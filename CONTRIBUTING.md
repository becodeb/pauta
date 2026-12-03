# Contributing

Thanks for helping. Pauta is small on purpose: Flask, SQLite and vanilla JS, no build step.

- Run the tests before opening a PR: `.venv/bin/python -m unittest discover -s tests` (setup in the README). TikTok is faked; keep it that way.
- Add a test with every behavior change. Security-relevant rules (CSRF, user isolation, SSRF, signed URLs, "the API can never confirm") have tests that must keep passing.
- Do not weaken the consent flow: nothing may be scheduled or published without the creator confirming in the composer. The API stays draft-only.
- The composer must keep following TikTok's Content Sharing Guidelines (see the checklist in the README). No default privacy level, no pre-checked interactions.
- UI strings live in `pauta/i18n.py` in Spanish (neutral Rioplatense voseo) and English; add both.
- Vanilla JS only, mobile first, keep it accessible (labels, focus, contrast, light and dark).
- Use [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `test:`...).
- Never log tokens, secrets or video contents.

Security issues: write to becodestudio@gmail.com instead of opening a public issue.
