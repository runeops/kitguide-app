/* One feature-plan editor for the browser dashboard and the React desktop host. */
(() => {
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  class FeatureOwnerEditor extends HTMLElement {
    connectedCallback() {
      this.selected = new Set(); this.editing = null; this.goals = ''; this.search = ''; this.notice = '';
      this.onclick = event => { event.stopPropagation(); const button = event.target.closest('[data-fp]'); if (button && !this.busy) void this.act(button); };
      this.onsubmit = event => { event.preventDefault(); if (!this.busy) void this.act(this.querySelector('[data-fp="save"]')); };
      this.onchange = event => {
        const target = event.target;
        if (target.matches('[data-suggestion]')) { target.checked ? this.selected.add(target.dataset.suggestion) : this.selected.delete(target.dataset.suggestion); this.updateAccept(); }
        if (target.matches('[data-goals]')) this.goals = target.value;
      };
      this.oninput = event => {
        if (event.target.matches('[data-search]')) { this.search = event.target.value; this.querySelector('[data-rows]').innerHTML = this.cards(); }
      };
      this.render();
    }
    set transport(callback) { this.call = callback; void this.load(); }
    async load() {
      try { this.plan = await this.call('snapshot', {}); this.render(); }
      catch (error) { this.error = String(error.message || error); this.render(); }
    }
    addon(id) { return this.plan.addons.find(a => a.id === id)?.name || id || 'Unassigned'; }
    evidence(rows) {
      if (!rows || !rows.length) return '';
      return `<ul>${rows.map(item => `<li>${esc(item.kind || 'link')}: ${esc(item.url || '')}${item.date ? ` (${esc(item.date)})` : ''}${item.quote ? ` — ${esc(item.quote)}` : ''}</li>`).join('')}</ul>`;
    }
    overlap(item) {
      const overlap = item && item.overlap;
      if (!overlap) return '';
      const notes = (overlap.with || []).map(row => `${esc(row.feature || row.url || 'addon')}: ${esc(row.detail || '')}`).join(' ');
      return `<p>Overlap ${esc(overlap.rating || '')}${notes ? ` — ${notes}` : ''}</p>`;
    }
    assignments(row) {
      const supports = Array.isArray(row.supports) ? row.supports : [];
      return `<p><strong>${esc(this.addon(row.owner))}</strong> — ${esc(row.scope || 'Main responsibility')}</p>${supports.map(s => `<p class="fp-support">＋ <strong>${esc(this.addon(s.addon))}</strong> — ${esc(s.role)}</p>`).join('')}`;
    }
    cards() {
      if (!this.plan) return '';
      const rows = this.plan.features.filter(f => (this.showRemoved || !f.hidden) && `${f.name} ${f.scope} ${this.addon(f.owner)} ${f.supports.map(s => this.addon(s.addon)).join(' ')}`.toLowerCase().includes(this.search.toLowerCase()));
      return rows.length ? rows.map(f => `<article class="fp-card"><header><h3>${esc(f.name)}</h3><button type="button" data-fp="edit" data-key="${esc(f.feature)}" ${this.busy ? 'disabled' : ''}>Edit</button></header>${this.assignments(f)}${f.notes ? `<p class="fp-muted">${esc(f.notes)}</p>` : ''}<small>${f.hidden ? 'Removed · ' : ''}${f.protected ? 'Protected from future drafts' : 'Open to draft suggestions'} · ${esc(f.origin)}</small></article>`).join('') : '<div class="fp-empty"><h3>No features here yet</h3><p>Add a job manually, or ask Codex for a starting draft using your installed addons.</p></div>';
    }
    options(chosen) {
      const ids = [...new Set([...this.plan.addons.map(a => a.id), ...this.plan.features.flatMap(f => [f.owner, ...f.supports.map(s => s.addon)]), chosen].filter(Boolean))];
      return `<option value="">Unassigned</option>${ids.map(id => `<option value="${esc(id)}" ${id === chosen ? 'selected' : ''}>${esc(this.addon(id))}${!this.plan.addons.some(a => a.id === id) ? ' (not in this collection)' : ''}</option>`).join('')}`;
    }
    form() {
      const f = this.editing;
      return `<form class="fp-form"><h3>${f.feature ? 'Edit feature' : 'Add a feature'}</h3><div class="fp-grid"><label>Feature name<input name="name" required maxlength="100" value="${esc(f.name)}" placeholder="For example, guide navigation"></label><label>Main addon<select name="owner">${this.options(f.owner)}</select></label></div><label>Main addon's job<input name="scope" maxlength="500" value="${esc(f.scope)}" placeholder="For example, choose the route and next objective"></label><h4>Works with</h4>${f.supports.map((s, i) => `<div class="fp-pair" data-pair><label>Supporting addon<select name="addon">${this.options(s.addon)}</select></label><label>Its separate job<input name="role" required maxlength="300" value="${esc(s.role)}" placeholder="For example, display the navigation arrow"></label><button type="button" data-fp="unpair" data-index="${i}" aria-label="Remove supporting addon ${i + 1}">Remove</button></div>`).join('')}<button type="button" data-fp="pair" ${f.supports.length >= 5 ? 'disabled' : ''}>＋ Pair another addon</button><label>Private notes (not sent to AI)<input name="notes" maxlength="1000" value="${esc(f.notes)}"></label><label class="fp-check"><input name="protected" type="checkbox" ${f.protected ? 'checked' : ''}> Protect this choice from future drafts</label><div class="fp-actions"><button type="button" class="fp-primary" data-fp="save">Save feature</button><button type="button" data-fp="cancel">Cancel</button>${f.feature ? `<button type="button" data-fp="remove">${f.hidden ? 'Keep removed' : 'Remove feature'}</button>` : ''}</div></form>`;
    }
    readForm() {
      const form = this.querySelector('.fp-form');
      if (!form) return;
      const field = name => form.elements.namedItem(name);
      this.editing = {...this.editing, name: field('name').value, owner: field('owner').value, scope: field('scope').value,
        notes: field('notes').value, protected: field('protected').checked,
        supports: [...form.querySelectorAll('[data-pair]')].map(row => ({addon: row.querySelector('select').value, role: row.querySelector('input').value}))};
    }
    draft() {
      const d = this.plan.draft;
      if (!d) return '';
      const waypoint = d.source === 'waypoint';
      const ops = {set_owner:'Change owner', add_feature:'New feature', add_support:'Add a supporting addon', remove_support:'Remove a supporting addon', hide_feature:'Hide feature', edit_scope:'Change the main job'};
      const skipped = Array.isArray(d.skipped) ? d.skipped : [];
      const skippedHtml = skipped.length ? `<ul>${skipped.map(item => `<li><strong>${esc(item.name || item.feature)}</strong> — ${esc(item.reason)}${item.detail ? ` ${esc(item.detail)}` : ''}</li>`).join('')}</ul>` : (d.skipped_protected ? `<p>${d.skipped_protected} suggestions were excluded because those choices are protected.</p>` : '');
      const conflicts = Array.isArray(d.conflicts) ? d.conflicts : [];
      const conflictHtml = conflicts.map(item => `<article class="fp-card"><header><h3>${esc(item.name || item.feature || 'Proposal')}</h3><small>${String(item.conflict || '').startsWith('Stale') ? 'Stale' : 'Not applied'}</small></header><p role="status">${esc(item.conflict)}</p>${item.detail ? `<p class="fp-muted">${esc(item.detail)}</p>` : ''}</article>`).join('');
      const stale = waypoint ? 'Your plan or collection changed. Import a fresh Waypoint file before accepting suggestions.' : 'Your plan or collection changed. Generate a fresh draft before accepting suggestions.';
      return `<section class="fp-draft"><h3>${waypoint ? 'Review Waypoint proposals' : 'Review your AI draft'}</h3><p>${waypoint ? 'Select what you want to keep. Accepting changes the plan only. Nothing is installed, and protected choices stay as they are.' : 'Suggestions only. Select what you want to keep. Nothing changes in WoW.'}</p>${d.revision_note ? `<p role="status">${esc(d.revision_note)}</p>` : ''}${skippedHtml}${d.stale ? `<p role="alert">${stale}</p>` : ''}<div class="fp-actions"><button type="button" data-fp="select" ${d.stale ? 'disabled' : ''}>Select all suggestions</button><button type="button" data-fp="clear">Clear selection</button><button type="button" class="fp-primary" data-fp="accept" ${!this.selected.size || d.stale ? 'disabled' : ''}>Accept selected (${this.selected.size})</button></div>${d.suggestions.length ? d.suggestions.map(s => `<article class="fp-card"><label class="fp-check"><input type="checkbox" data-suggestion="${esc(s.id)}" ${this.selected.has(s.id) ? 'checked' : ''} ${d.stale ? 'disabled' : ''}><strong>${esc(s.name)}</strong><small>${esc(s.op ? (ops[s.op] || s.op) : (s.feature ? 'Change' : 'New feature'))}</small></label>${s.before ? `<details><summary>Current choice</summary>${this.assignments(s.before)}</details>` : ''}${this.assignments(s)}<p class="fp-muted">${esc(s.reason)}</p>${s.confidence ? `<small>${esc(s.confidence)}</small>` : ''}${this.evidence(s.evidence)}</article>`).join('') : '<p>No changes suggested. Your protected choices were kept.</p>'}${conflictHtml}</section>`;
    }
    suggested() {
      const rows = Array.isArray(this.plan.suggested_addons) ? this.plan.suggested_addons : [];
      if (!rows.length) return '';
      return `<section class="fp-suggested"><h3>Suggested addons</h3><p>These are not installed. Import did not change your collection. The only action opens the usual install flow.</p>${rows.map(item => `<article class="fp-card"><header><h3>${esc(item.name || 'Suggested addon')}</h3><button type="button" data-fp="install" data-url="${esc(item.url || '')}" ${item.url ? '' : 'disabled'} aria-label="Open the install flow for ${esc(item.name || 'this addon')}. This does not install it.">Open install</button></header>${item.version_seen ? `<small>Version seen ${esc(item.version_seen)}</small>` : ''}${item.recommendation ? `<small>${esc(item.recommendation)}</small>` : ''}<p>${esc(item.reason || '')}</p>${this.overlap(item)}${this.evidence(item.evidence)}${item.folders && item.folders.length ? `<small>Folders ${esc(item.folders.join(', '))}</small>` : ''}</article>`).join('')}</section>`;
    }
    updateAccept() { const button = this.querySelector('[data-fp="accept"]'); if (button) { button.textContent = `Accept selected (${this.selected.size})`; button.disabled = this.busy || !this.selected.size || this.plan.draft.stale; } }
    render() {
      if (!this.isConnected) return;
      this.classList.add('feature-editor');
      this.innerHTML = `<div class="fp-status" role="${this.error ? 'alert' : 'status'}">${esc(this.error || this.notice || '')}</div>${this.busy ? `<p role="status">${esc(this.busyText || 'Saving your choices…')}</p><progress aria-label="Feature plan action"></progress>` : ''}`;
      if (!this.plan) { this.innerHTML += '<p>Opening your feature plan…</p>'; return; }
      this.innerHTML += `<fieldset ${this.busy ? 'disabled' : ''}><div class="fp-actions"><button type="button" class="fp-primary" data-fp="new">＋ Add feature</button><button type="button" data-fp="refresh">Refresh plan</button><button type="button" data-fp="export">Export plan</button><button type="button" data-fp="import">Import Waypoint proposals</button><button type="button" data-fp="removed">${this.showRemoved ? 'Hide removed' : 'Show removed'}</button>${this.plan.can_undo ? '<button type="button" data-fp="undo">Undo last accepted batch</button>' : ''}</div><p class="fp-muted">A plan for who handles each job. Saving choices does not toggle addon settings or affect updates. Export writes a file you can hand to Waypoint. Import only fills the review list.</p>${this.editing ? this.form() : ''}<details class="fp-ai" ${this.aiOpen ? 'open' : ''}><summary>Optional · Draft with my ChatGPT subscription</summary><p>Uses your Codex CLI ChatGPT sign-in. Sends addon names and versions, feature names and jobs, and the goals below. Private notes, character settings and logs stay here. No API billing fallback.</p><p>Existing and manual choices stay protected. Uncheck protection in a feature's editor to let a draft reconsider it.</p><label>What would you like help organizing?<input data-goals maxlength="1500" value="${esc(this.goals)}" placeholder="For example, one quest announcer and complementary navigation addons"></label><button type="button" data-fp="draft" ${!this.plan.addons.some(a => a.installed) ? 'disabled' : ''}>Generate draft with Codex</button><small>Requires Codex CLI signed in with ChatGPT. Manual editing works without it. Drafts are suggestions, not verified addon capabilities.</small></details>${this.draft()}${this.suggested()}<label>Find a feature or addon<input type="search" data-search value="${esc(this.search)}" placeholder="Search your feature plan"></label><div class="fp-cards" data-rows>${this.cards()}</div></fieldset>`;
    }
    async act(button) {
      const action = button.dataset.fp;
      this.error = ''; this.notice = '';
      this.aiOpen = this.querySelector('.fp-ai')?.open;
      this.goals = this.querySelector('[data-goals]')?.value || this.goals;
      if (action === 'new') this.editing = {feature:'', name:'', scope:'', owner:'', supports:[], notes:'', protected:true};
      else if (action === 'edit') this.editing = structuredClone(this.plan.features.find(f => f.feature === button.dataset.key));
      else if (action === 'cancel') this.editing = null;
      else if (action === 'removed') this.showRemoved = !this.showRemoved;
      else if (action === 'pair' || action === 'unpair') { this.readForm(); action === 'pair' ? this.editing.supports.push({addon:'',role:''}) : this.editing.supports.splice(Number(button.dataset.index),1); }
      else if (action === 'select' || action === 'clear') { this.selected = new Set(action === 'select' ? this.plan.draft.suggestions.map(s => s.id) : []); }
      else if (action === 'install') {
        const url = button.dataset.url;
        if (url) this.dispatchEvent(new CustomEvent('install-addon', {bubbles: true, detail: {url}}));
        return;
      }
      else if (action === 'export') {
        this.busy = true; this.busyText = 'Choosing where to save the feature plan…'; this.render();
        try {
          const result = await this.call('export', {});
          this.notice = result?.message || 'Feature plan exported.';
        } catch (error) { this.error = String(error.message || error); }
        finally { this.busy = false; }
      }
      else {
        this.readForm();
        if (action === 'save' && !this.querySelector('form').reportValidity()) return;
        const payload = {revision: this.plan.revision};
        let operation = action;
        if (action === 'save' || action === 'remove') Object.assign(payload, this.editing, {action});
        if (action === 'draft') Object.assign(payload, {goals:this.goals});
        if (action === 'accept') Object.assign(payload, {draft_id:this.plan.draft.id, ids:[...this.selected]});
        if (action === 'refresh') operation = 'snapshot';
        this.busy = true; this.busyText = action === 'draft' ? 'Codex is drafting suggestions. Your choices stay unchanged. This can take a few minutes.' : action === 'import' ? 'Reading the Waypoint file. Nothing is installed, and your choices stay unchanged until you accept.' : 'Saving your feature plan…'; this.render();
        try {
          this.plan = await this.call(operation, payload);
          if (['save','remove'].includes(action)) this.editing = null;
          this.selected = new Set();
          this.notice = this.plan.message || (action === 'draft' ? 'Draft ready. Choose the suggestions you want to accept.' : action === 'accept' ? 'Selected suggestions accepted. Unselected suggestions remain available.' : 'Your feature plan is up to date.');
          if (this.plan.synced === false) this.notice += ' Saved; the local report mirror needs refreshing.';
          this.dispatchEvent(new CustomEvent('plan-changed', {bubbles:true}));
        } catch (error) { this.error = String(error.message || error); }
        finally { this.busy = false; }
      }
      this.render();
      if (['new','edit','pair'].includes(action)) this.querySelector('.fp-form input')?.focus();
    }
  }
  if (!customElements.get('feature-owner-editor')) customElements.define('feature-owner-editor', FeatureOwnerEditor);
})();
