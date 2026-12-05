"""Run once daily on the subscriber host, not on the personal dashboard."""
import os
from .subscriber_matching import DOMAINS
from .subscribers import Subscribers, send_daily, origin, secret
from .discovery import candidates
from .delivery import send_smtp

def main():
    origin()
    secret()
    # Expand the shared discovery filter for the supported technical domains.
    os.environ["AGENT_ROLE_KEYWORDS"] = ",".join(sorted({term for terms in DOMAINS.values() for term in terms}))
    os.environ["AGENT_LOCATIONS"] = ""
    store = Subscribers(os.environ["SUBSCRIBER_DB"])
    send_daily(store, candidates(), send_smtp)

if __name__ == "__main__":
    main()
