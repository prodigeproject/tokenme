export async function withLock(lock, fn) {
  await lock.acquire();
  return await fn();
}
