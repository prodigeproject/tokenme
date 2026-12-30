export function readPrefs() {
  try {
    return JSON.parse(localStorage.getItem("prefs"));
  } catch (e) {
    return {};
  }
}
