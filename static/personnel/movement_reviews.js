document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('[data-movement-table-frame]').forEach((frame, frameIndex) => {
        const top = frame.querySelector('[data-movement-top-scroll]');
        const bottom = frame.querySelector('[data-movement-table-scroll]');
        const table = frame.querySelector('.movement-review-table');
        if (!top || !bottom || !table) return;

        const spacer = top.firstElementChild;
        const tableWidthKey = `movement-review-table-v2-${frameIndex}`;
        const storedTableWidth = Number(localStorage.getItem(tableWidthKey));
        if (storedTableWidth > bottom.clientWidth) table.style.width = `${storedTableWidth}px`;
        const resizeSpacer = () => {
            spacer.style.width = `${table.scrollWidth}px`;
            top.classList.toggle('is-scrollable', table.scrollWidth > bottom.clientWidth + 1);
        };
        let syncing = false;
        const sync = (source, target) => {
            if (syncing) return;
            syncing = true;
            target.scrollLeft = source.scrollLeft;
            requestAnimationFrame(() => { syncing = false; });
        };
        top.addEventListener('scroll', () => sync(top, bottom));
        bottom.addEventListener('scroll', () => sync(bottom, top));

        table.querySelectorAll('thead th').forEach((cell, columnIndex) => {
            const key = `movement-review-column-v2-${frameIndex}-${columnIndex}`;
            const stored = Number(localStorage.getItem(key));
            if (stored >= 56) {
                cell.style.width = `${stored}px`;
                cell.style.minWidth = `${stored}px`;
            }
            const handle = document.createElement('span');
            handle.className = 'movement-column-resizer';
            handle.setAttribute('aria-hidden', 'true');
            cell.appendChild(handle);
            handle.addEventListener('pointerdown', (event) => {
                event.preventDefault();
                handle.setPointerCapture(event.pointerId);
                handle.classList.add('is-resizing');
                const startX = event.clientX;
                const startWidth = cell.getBoundingClientRect().width;
                const startTableWidth = Math.max(table.scrollWidth, table.getBoundingClientRect().width);
                const move = (moveEvent) => {
                    const delta = moveEvent.clientX - startX;
                    const width = Math.max(48, startWidth + delta);
                    cell.style.width = `${width}px`;
                    cell.style.minWidth = `${width}px`;
                    table.style.width = `${Math.max(bottom.clientWidth, startTableWidth + delta)}px`;
                    resizeSpacer();
                };
                const stop = () => {
                    handle.classList.remove('is-resizing');
                    localStorage.setItem(key, String(Math.round(cell.getBoundingClientRect().width)));
                    localStorage.setItem(tableWidthKey, String(Math.round(table.getBoundingClientRect().width)));
                    handle.removeEventListener('pointermove', move);
                    handle.removeEventListener('pointerup', stop);
                    handle.removeEventListener('pointercancel', stop);
                };
                handle.addEventListener('pointermove', move);
                handle.addEventListener('pointerup', stop);
                handle.addEventListener('pointercancel', stop);
            });
        });
        resizeSpacer();
        new ResizeObserver(resizeSpacer).observe(table);
    });

    document.querySelectorAll('[data-cancel-dialog-open]').forEach((button) => {
        const dialog = document.getElementById(button.dataset.cancelDialogOpen);
        if (dialog) button.addEventListener('click', () => dialog.showModal());
    });
    document.querySelectorAll('.movement-cancel-dialog').forEach((dialog) => {
        dialog.querySelectorAll('[data-dialog-close]').forEach((button) => {
            button.addEventListener('click', () => dialog.close());
        });
        dialog.addEventListener('click', (event) => {
            if (event.target === dialog) dialog.close();
        });
    });
});
