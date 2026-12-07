# sstack test stub, not remember's code: prints an entry-header ERE.
import sys
if sys.argv[1:] == ["--ere", "entry"]:
    print(r"^## ([0-9]{2}:[0-9]{2}|[0-9]{1,2}:[0-9]{2} (AM|PM)) \|")
else:
    sys.exit(2)
