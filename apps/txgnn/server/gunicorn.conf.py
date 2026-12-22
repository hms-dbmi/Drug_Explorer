# gunicorn settings for the container (see Dockerfile). Override the worker
# and thread counts with WEB_CONCURRENCY and GUNICORN_THREADS.
import os

bind = '0.0.0.0:8000'

# Requests mostly wait on Neo4j, so a few threaded workers go a long way.
worker_class = 'gthread'
workers = int(os.environ.get('WEB_CONCURRENCY', '2'))
threads = int(os.environ.get('GUNICORN_THREADS', '4'))

# The slowest route (/api/attention_pair) should finish well within this;
# a worker stuck longer than this is killed and replaced.
timeout = 60
graceful_timeout = 30
keepalive = 5

# Recycle workers now and then to bound memory growth.
max_requests = 1000
max_requests_jitter = 100

# Worker heartbeat files go to /dev/shm, a tmpfs that is world-writable
# (sticky) even with a read-only root filesystem. Not /tmp: on Fargate the
# /tmp volume is root-owned, so the app user (uid 10001) can't write there.
worker_tmp_dir = '/dev/shm'

# No control socket: nothing uses it, and it would need a writable path.
control_socket_disable = True

# Keep request lines and headers small.
limit_request_line = 4094
limit_request_fields = 50
limit_request_field_size = 8190

# Logs to stdout/stderr for the container runtime. The access log has the
# request line only (no headers, no bodies).
accesslog = '-'
errorlog = '-'
loglevel = 'info'
