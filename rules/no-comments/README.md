# no-comments ast-grep rules

One rule file per ast-grep language, matching that grammar's comment node
kind (`comment`, or `line_comment`/`block_comment`/`multiline_comment` where
the grammar splits them). Severity is `warning` on purpose:
`scripts/check-no-comments.sh` owns the verdict (diff scoping, exclusions,
functional-directive allowlist) and exits 1 itself.

Coverage notes (ast-grep 0.51.4):

- TypeScript, Tsx, JavaScript (incl. JSX), Python, Go, Rust, Java, Kotlin,
  Swift, C, Cpp, Css: native rules in this directory.
- SCSS: no SCSS grammar in ast-grep. The checker runs the Css rule for
  block comments plus a fallback line scan for `//`.
- SQL: no SQL grammar in ast-grep. The checker uses a fallback scan
  (`--`, `#`, block comments).
- Shell, HTML/Smarty, Vue, PowerShell: fallback scans in the checker.

Run manually, e.g.:

    ast-grep scan --rule rules/no-comments/typescript.yml path/to/file.ts
