---
name: feature
description: Use when adding a feature, option, function or file to existing code.
---
# Adding a feature

1. **Look first.** Read the files you will change and find a similar existing feature (grep for it). Copy its
   style: naming, argument handling, output format, error handling, docstrings.
2. **Plan** with todo_write when there are three or more steps (code, tests, docs).
3. **Implement** the smallest version that fully meets the request. Do not add options nobody asked for.
4. **Test.** Add tests next to the existing ones, in the same style, covering the normal case and one edge case.
   Run the whole test suite. If the project has no tests, run the new code once to show it works.
5. **Document** it where similar features are documented (README, help text, docstrings).
6. **Report** what you added and how you checked it.
