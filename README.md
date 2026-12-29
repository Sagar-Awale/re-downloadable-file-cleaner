# Re-downloadable file cleaner

**Problem:** Your disk is full and you can't tell which big files are safe to delete. You either keep everything or risk losing something you can't get back.

**Solution:** Computers often save the web address a file was downloaded from. The tool uses it to find files you could download again, swaps them for tiny placeholders and fetches them back when you need them.

## How to run it

Requires Python 3 (standard library only, no extra packages). Currently supports macOS (`kMDItemWhereFroms`).

Find files with a working saved web address, largest first:

```bash
python3 -m rdfc find ~/Downloads
```

Preview swapping a file for a tiny `.redownload` placeholder (dry-run by default; streams and verifies the online copy without saving a second copy):

```bash
python3 -m rdfc swap ~/Downloads/example.dmg
```

Actually perform the swap:

```bash
python3 -m rdfc swap ~/Downloads/example.dmg --apply
```

Restore a swapped file back to its original name and date:

```bash
python3 -m rdfc restore ~/Downloads/example.dmg.redownload
```

Run the test suite (uses a local HTTP server and a temporary folder; never touches your real files):

```bash
python3 -m unittest discover -s tests -v
```
