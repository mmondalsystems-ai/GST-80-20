(() => {
  const form = document.getElementById('restore-form');
  if (!form) return;
  const status = document.getElementById('restore-status');
  const post = async (url, body) => {
    const response = await fetch(url, {method: 'POST', body, credentials: 'same-origin'});
    const content = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(content.detail || 'The request failed. Please try again.');
    return content;
  };
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const file = form.elements.backup.files[0];
    if (!file || file.size > 32000000) { status.textContent = 'Choose a backup no larger than 32 MB.'; return; }
    const button = form.querySelector('button[type=submit]');
    button.disabled = true;
    const csrf = form.elements.csrf_token_value.value;
    try {
      const start = new FormData(); start.append('csrf_token_value', csrf);
      const {token, chunk_size} = await post('/admin/backup/start', start);
      for (let offset = 0; offset < file.size; offset += chunk_size) {
        const body = new FormData();
        body.append('csrf_token_value', csrf); body.append('token', token); body.append('offset', offset);
        body.append('chunk', file.slice(offset, offset + chunk_size), 'chunk');
        await post('/admin/backup/chunk', body);
        status.textContent = `Uploading ${Math.min(100, Math.round((offset + chunk_size) / file.size * 100))}%`;
      }
      status.textContent = 'Validating and restoring. Please wait.';
      const finish = new FormData();
      finish.append('csrf_token_value', csrf); finish.append('token', token);
      finish.append('password', form.elements.password.value); finish.append('confirmation', form.elements.confirmation.value);
      const result = await post('/admin/backup/restore', finish);
      status.textContent = result.message;
      window.location.assign('/login');
    } catch (error) { status.textContent = error.message; button.disabled = false; }
  });
})();
