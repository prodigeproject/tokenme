export function readPrefs() {
  return JSON.parse(localStorage.getItem("prefs"));
}
