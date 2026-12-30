export async function withLock(lock, fn) {
  await lock.acquire();
  try {
    return await fn();
  } finally {
    lock.release();
  }
}
