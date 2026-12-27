# A stand-in for a Kaggle runtime: same Python and jupyter_server pins as Kaggle/docker-python.
FROM python:3.13-slim
ARG IPYKERNEL=ipykernel
RUN apt-get -qq update && apt-get -qq install -y --no-install-recommends openssh-server >/dev/null && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -q "jupyter_server==2.12.5" "${IPYKERNEL}" numpy \
 && mkdir -p /kaggle/working /kaggle/input
WORKDIR /kaggle/working
EXPOSE 8888
CMD ["jupyter", "server", "--ip=0.0.0.0", "--port=8888", "--allow-root", "--no-browser", \
     "--ServerApp.token=", "--ServerApp.password=", "--ServerApp.disable_check_xsrf=True", \
     "--ServerApp.allow_origin=*", "--ServerApp.base_url=/k/1/test-token/proxy/", \
     "--ServerApp.root_dir=/kaggle/working"]
