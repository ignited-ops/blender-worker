#!/bin/bash
# 构建前：升级打包工具（和公司其他 Python 服务的做法一致）。
set -e

echo "Configuring Git SSL settings..."
git config --global http.sslVerify false

echo "Upgrading pip, setuptools, and wheel..."
/root/BASE_VIRTUAL_ENV/bin/pip install --no-cache-dir --upgrade pip
/root/BASE_VIRTUAL_ENV/bin/pip install --no-cache-dir --upgrade setuptools
/root/BASE_VIRTUAL_ENV/bin/pip install --no-cache-dir --upgrade wheel

echo "Pre-build preparation completed successfully!"
