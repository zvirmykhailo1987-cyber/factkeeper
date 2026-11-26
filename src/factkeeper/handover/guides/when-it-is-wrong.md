# Guide: when it is wrong (one page)

**A finding is wrong.** Reject it and say why. It will not come back while the facts stay the same.

**An accepted change was wrong.** Log, then Revert. If the passage was edited since, the tool refuses and you restore it by hand.

**It missed something.** Look at the page in the console: statements it read are marked, the rest it did not understand. Write the value in a plain field and check again.

**It reads a value wrongly.** Usually a date without a year, an amount without a currency, or two deals in one sentence. Make the sentence say it.

**The log does not verify.** Stop accepting. Compare with the last backup. Somebody wrote to the database around the tool.

**A write was interrupted.** Open the workspace again. The tool looks at the file and finishes or cancels the write, and says so in the log.
