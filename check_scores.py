"""Run the course scorer with a reliable exit status without editing score.py."""

from contextlib import redirect_stdout
from io import StringIO
import re
import sys

import score


def main():
    captured = StringIO()
    output = sys.stdout
    class ScoreOutput:
        def write(self, text):
            captured.write(text)
            return output.write(text)

        def flush(self):
            output.flush()

    with redirect_stdout(ScoreOutput()):
        score.main()
    matches = re.findall(r"^Score: (\d+) of (\d+)\s*$", captured.getvalue(), re.M)
    # The course's full-credit language target is 95%; preserve the strict
    # complete-pass gate for the other tools.
    required = 95 if len(sys.argv)>1 and sys.argv[1]=='language' else 100
    return 0 if matches and all(int(total)>0 and int(passed)*100>=int(total)*required
                               for passed,total in matches) else 1


if __name__ == "__main__":
    sys.exit(main())
