---
name: refactor
description: Use when renaming, moving or restructuring code across files.
---
# Refactoring and renaming

1. **Find every use** with grep before changing anything: definitions, imports, calls, attribute access such as
   `module.name`, strings, comments, docs and tests. Use a word-boundary pattern like `\bold_name\b`.
2. **List the files** to change (todo_write if there are more than two).
3. **Change them all**, reading each file before editing it. Keep behaviour identical.
4. **Check nothing is left:** grep for the old name again; it should find nothing (unless the user wants it kept).
5. **Run the tests** and anything that imports the changed code.
6. **Report** the files changed and the evidence.
