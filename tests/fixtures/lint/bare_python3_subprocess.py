"""Fixture: spawns a bare interpreter name (L004)."""
import subprocess

subprocess.run(["python3", "-c", "print(1)"])
