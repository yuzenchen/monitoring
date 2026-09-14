FROM python:3.12-slim
RUN pip install --no-cache-dir pyyaml==6.0.2 jinja2==3.1.4
WORKDIR /work
ENTRYPOINT ["python"]
CMD ["tools/gen_config.py"]
