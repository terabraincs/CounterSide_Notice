(() => {
  const input = document.querySelector('#notice-search');
  const form = document.querySelector('#notice-search-form');
  const list = document.querySelector('#notice-list');
  const rows = [...document.querySelectorAll('.notice-row')];
  const sortTabs = [...document.querySelectorAll('.sort-tab')];
  const empty = document.querySelector('#empty-message');
  if (!input || !list) return;

  const originalOrder = new Map(rows.map((row, index) => [row, index]));
  const createdAt = (row) => Date.parse(row.dataset.createdAt || '') || 0;

  const filterRows = () => {
    const query = input.value.trim().toLocaleLowerCase('ko');
    let visible = 0;
    rows.forEach((row) => {
      const match = !query || row.dataset.search.toLocaleLowerCase('ko').includes(query);
      row.hidden = !match;
      if (match) visible += 1;
    });
    empty.hidden = visible !== 0;
  };

  const sortRows = (mode) => {
    const direction = mode === 'oldest' ? 1 : -1;
    rows.sort((left, right) => {
      const dateDifference = createdAt(left) - createdAt(right);
      return (dateDifference * direction) || (originalOrder.get(left) - originalOrder.get(right));
    });
    rows.forEach((row) => list.appendChild(row));
    sortTabs.forEach((tab) => {
      const active = tab.dataset.sort === mode;
      tab.classList.toggle('is-active', active);
      tab.setAttribute('aria-selected', String(active));
    });
  };

  input.addEventListener('input', filterRows);
  form?.addEventListener('submit', (event) => {
    event.preventDefault();
    filterRows();
  });
  sortTabs.forEach((tab) => {
    tab.addEventListener('click', () => sortRows(tab.dataset.sort));
  });
})();
