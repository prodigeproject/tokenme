import subprocess


def archive(path):
    subprocess.run(["tar", "czf", "out.tgz", path], check=True)
