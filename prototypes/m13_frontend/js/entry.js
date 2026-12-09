document.querySelector('#reset').onclick = () => {
  for (const key of Object.keys(localStorage)) {
    if (key.startsWith('jarvis-m13:')) localStorage.removeItem(key);
  }
  document.querySelector('#notice').textContent = 'Demo state reset for all concepts.';
};
