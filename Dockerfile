FROM python:3.12-slim AS builder

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY . .

# hooks/build_stamp.py puts this revision in the footer; override it per
# deploy, e.g. GIT_COMMIT=$(git rev-parse --short HEAD) docker compose ...
ARG GIT_COMMIT=unknown
ENV GIT_COMMIT=${GIT_COMMIT}

RUN mkdocs build --clean --strict

FROM nginxinc/nginx-unprivileged:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/site /usr/share/nginx/html

EXPOSE 8789

CMD ["nginx", "-g", "daemon off;"]
