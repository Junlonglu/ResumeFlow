# ResumeFlow 前端镜像：Vue/Vite 构建产物由 Nginx 托管，并把 /api 反代到后端。
# 构建阶段使用 glibc 的 node:22-slim（避免 Alpine musl 下 lightningcss 原生二进制解析失败），
# 运行阶段仍使用极轻量的 nginx-unprivileged:1.27-alpine，最终镜像体积不变。
FROM node:22-slim AS build

WORKDIR /app

# 构建期环境变量（固化进静态产物，不要依赖容器内 .env）
ARG VITE_API_BASE_URL=/api
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL
ARG VITE_ICP_RECORD=
ENV VITE_ICP_RECORD=$VITE_ICP_RECORD

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

USER nginx
EXPOSE 8080
