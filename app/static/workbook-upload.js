(() => {
  const form = document.getElementById('cloud-calculation');
  if (!form) return;
  const status = document.getElementById('upload-status');
  const fields = ['daybook', 'voucher', 'creditors'];
  async function post(url, body) {
    const response = await fetch(url, {method: 'POST', body, credentials: 'same-origin'});
    if (!response.ok) throw new Error('Upload failed. Check the file size and try again.');
    return response.json();
  }
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      const csrf = form.elements.csrf_token_value.value;
      for (const field of fields) {
        const input = form.elements[field], file = input.files[0];
        if (!file || !file.name.toLowerCase().endsWith('.xlsx')) throw new Error('Select all three .xlsx files.');
        const start = new FormData(); start.append('csrf_token_value', csrf);
        const session = await post('/gst8020/new/upload/start', start);
        for (let offset = 0; offset < file.size; offset += session.chunk_size) {
          const body = new FormData(); body.append('csrf_token_value', csrf); body.append('token', session.token);
          body.append('offset', offset); body.append('chunk', file.slice(offset, offset + session.chunk_size), 'chunk');
          await post('/gst8020/new/upload/chunk', body);
          status.textContent = `Uploading ${file.name}: ${Math.min(100, Math.round((offset + session.chunk_size) / file.size * 100))}%`;
        }
        for (const [suffix, value] of [['token', session.token], ['name', file.name]]) {
          const hidden = document.createElement('input'); hidden.type = 'hidden'; hidden.name = `${field}_${suffix}`;
          hidden.value = value; form.appendChild(hidden);
        }
        input.disabled = true;
      }
      status.textContent = 'Calculating…';
      form.submit();
    } catch (error) {
      fields.forEach(field => { form.elements[field].disabled = false; });
      form.querySelectorAll('input[type="hidden"]').forEach(input => {
        if (fields.some(field => input.name === `${field}_token` || input.name === `${field}_name`)) input.remove();
      });
      status.textContent = error.message; button.disabled = false;
    }
  });
})();
