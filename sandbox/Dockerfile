FROM python:3.13-slim
# No pip and no set-uid programs: nothing here is useful for getting out.
RUN pip uninstall -y pip && find / -xdev -perm /6000 -type f -exec chmod a-s {} +
COPY server.py /server.py
HEALTHCHECK --interval=10s --timeout=8s --retries=3 CMD ["python", "-I", "-c", \
  "import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(7); s.connect('/run/sandbox/sandbox.sock'); s.sendall(b'{\"code\": \"print(1)\"}\\n'); assert b'1' in s.recv(100)"]
CMD ["python", "-I", "/server.py"]
