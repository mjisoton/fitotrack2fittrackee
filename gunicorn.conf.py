import os

bind = f"0.0.0.0:{os.getenv('PORT', '8000')}"

# A single process: the retry queue is drained by one background thread, so only one worker
# may run. Concurrency comes from threads (the work is I/O-bound).
workers = 1
worker_class = "gthread"
threads = int(os.getenv("THREADS", "4"))

# Access log to stdout, gunicorn's own log to stderr.
accesslog = "-"
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info").lower()
# %(U)s is the path without the query string, so ?token=... never reaches the logs.
access_log_format = '%(t)s %(h)s "%(m)s %(U)s" %(s)s %(B)s %(M)sms'
