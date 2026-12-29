# Demo with invented databases (tools/demo.py). Not an image for production use:
# there is no login and nothing is backed up.
#   docker build -t pgbackrest-gui-demo -f tools/demo.Dockerfile .
#   docker run --rm -p 127.0.0.1:5055:5055 pgbackrest-gui-demo
FROM python:3.13-slim
WORKDIR /demo
COPY dashboard/requirements.txt dashboard/
RUN pip install --no-cache-dir --require-hashes -r dashboard/requirements.txt
COPY CHANGELOG.md ./
COPY dashboard/VERSION dashboard/
COPY dashboard/app dashboard/app
COPY tools/demo.py tools/
USER nobody
ENV HOST=0.0.0.0 PYTHONUNBUFFERED=1
EXPOSE 5055
CMD ["python", "tools/demo.py"]
