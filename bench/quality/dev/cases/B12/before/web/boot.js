export function boot(isReady) {
  if (!isReady) {
    return;
  }
  start();
}
