(() => {
  const form = document.getElementById('calculation-bulk-form');
  if (!form) return;
  const boxes = [...document.querySelectorAll('.calculation-review-checkbox')];
  const all = document.getElementById('calculation-select-all');
  const count = document.getElementById('calculation-bulk-count');
  const items = document.getElementById('calculation-bulk-items');
  const ids = box => box.dataset.reviewIds.split(',').filter(Boolean);
  function update() {
    const selected = new Set(boxes.filter(box => box.checked).flatMap(ids));
    items.replaceChildren();
    selected.forEach(id => {
      const input = document.createElement('input');
      input.type = 'hidden'; input.name = 'item_ids'; input.value = id; items.appendChild(input);
    });
    count.textContent = `${selected.size} review item${selected.size === 1 ? '' : 's'} selected`;
    all.checked = boxes.length > 0 && boxes.every(box => box.checked);
    all.indeterminate = boxes.some(box => box.checked) && !all.checked;
  }
  boxes.forEach(box => box.addEventListener('change', () => {
    boxes.filter(other => other.dataset.reviewIds === box.dataset.reviewIds).forEach(other => { other.checked = box.checked; });
    update();
  }));
  all.addEventListener('change', () => { boxes.forEach(box => { box.checked = all.checked; }); update(); });
  form.addEventListener('submit', event => {
    const selected = items.querySelectorAll('input').length;
    if (!selected || selected > 500) {
      event.preventDefault();
      count.textContent = selected ? 'Select no more than 500 review items.' : 'Select at least one review item.';
    } else if (!window.confirm(`Apply this decision to ${selected} review item${selected === 1 ? '' : 's'}?`)) {
      event.preventDefault();
    }
  });
  all.disabled = boxes.length === 0;
  update();
})();
