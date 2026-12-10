---
name: explore
description: Use when asked where or how something works in the code, or before working in unfamiliar code.
---
# Exploring a codebase

1. Start broad and cheap: glob for likely file names, grep for the key words of the question (function names,
   error text, config keys, user-visible strings). Use output "files" first when a word is common.
2. Read only the promising files, and only the relevant ranges of long files.
3. Follow the calls: who calls this function, what does it call. Distinguish the code that decides something
   from code that merely uses or displays the result.
4. Answer precisely with file paths, function names and line numbers, and quote the deciding lines. Say what you
   did not verify.
