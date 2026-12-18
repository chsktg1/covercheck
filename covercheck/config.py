import os

DSN = os.environ.get(
    "COVERCHECK_DSN",
    "host=/var/run/postgresql dbname=covercheck user=root",
)
