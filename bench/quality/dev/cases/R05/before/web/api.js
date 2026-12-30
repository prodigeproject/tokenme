export function loadUser(id) {
  return fetch(`/api/users/${id}`)
    .then((r) => r.json())
    .catch(() => {
      showToast("Could not load user");
      return null;
    });
}
