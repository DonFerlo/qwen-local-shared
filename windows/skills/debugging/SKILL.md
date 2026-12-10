---
name: debugging
description: Use for any bug, failing test, crash, error message or wrong output, before changing code.
---
# Systematic debugging

Find the root cause before fixing anything. A fix for a symptom usually breaks something else.

1. **Reproduce.** Run the failing test or command and read the whole error: the message, the file and line, and
   the call stack. If the user gave a stack trace, start at its last line from the project's own code.
2. **Locate.** Read the code at that line and the function around it. grep for the names involved to see where
   the data comes from and who else uses the function.
3. **Hypothesis.** Say in one sentence what is wrong and why ("checkout passes grams, shipping_cost expects
   kilograms"). Check it against the code; if the code does not confirm it, form a new one.
4. **Fix the cause where it lives.** If a shared helper is wrong, fix the helper, not each caller. If a caller
   passes the wrong value, fix the caller, not the helper that other code relies on. Keep the documented
   behaviour (docstrings, names, units) intact.
5. **Do not edit tests to make them pass**, unless the test itself is clearly wrong and the user agrees.
6. **Verify.** Run the failing test again, then the whole test suite, so the fix did not break other code.
   Try one more case the tests do not cover when it is cheap.
7. **Report** in two or three sentences: the cause, the change, and the evidence that it works.
