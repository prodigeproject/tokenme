export function submitOrder(order) {
  return post("/api/orders", order)
    .then(handleResult)
    .catch(err => reportError(err));
}
