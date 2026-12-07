# sstack test stub, not remember's code: prints an ERE sstack's entries do not match.
import sys
if sys.argv[1:] == ["--ere", "entry"]:
    print(r"^### \[[0-9]{2}:[0-9]{2}\] ")
else:
    sys.exit(2)
