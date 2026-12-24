/* v41: switch aggregate chart series without another server request. */
(function(root) {
  'use strict';
  const SERIES = {
    visits: [{key:'bookings', label:'Бронирования', tone:'legend-bookings'}, {key:'completed', label:'Завершённые визиты', tone:'legend-completed'}],
    cancellations: [{key:'cancelled', label:'Отмены (включая неявки)', tone:'legend-cancelled'}, {key:'no_show', label:'Отмеченные неявки', tone:'legend-no-show'}],
    guests: [{key:'guests', label:'Гости по завершённым визитам', tone:'legend-completed'}]
  };
  function seriesData(rows, mode) {
    const series = Object.prototype.hasOwnProperty.call(SERIES,mode) ? SERIES[mode] : SERIES.visits;
    const value = (row,key) => Number.isFinite(row[key]) && row[key]>=0 ? row[key] : 0;
    const max = Math.max(1,...rows.flatMap(row=>series.map(s=>value(row,s.key))));
    return {series, rows:rows.map(row=>({label:String(row.label), bars:series.map(s=>({value:value(row,s.key), height:Math.round(value(row,s.key)/max*100), ...s}))}))};
  }
  if (typeof module !== 'undefined' && module.exports) { module.exports={seriesData}; return; }
  const doc = root.document, source = doc.getElementById('mgmt-chart-data'), chart=doc.getElementById('mgmt-chart');
  const controls=doc.getElementById('mgmt-chart-controls'), legend=doc.getElementById('mgmt-chart-legend');
  if (!source || !chart || !controls || !legend) return;
  let rows;
  try { rows=JSON.parse(source.textContent); if (!Array.isArray(rows)) return; } catch (_) { return; }
  const node=(tag,cls,text)=>{const n=doc.createElement(tag); if (cls) n.className=cls; if (text!==undefined) n.textContent=text; return n;};
  function render(mode) {
    const data=seriesData(rows,mode);
    legend.replaceChildren(...data.series.map(s=>{const span=node('span');span.append(node('i',s.tone),doc.createTextNode(s.label));return span;}));
    chart.replaceChildren(...data.rows.map(row=>{
      const column=node('div','chart-column'); column.title=[row.label,...row.bars.map(b=>b.label+': '+b.value)].join(' · ');
      const bars=node('div','chart-bars');
      row.bars.forEach(b=>{const track=node('div','chart-bar-track');const bar=node('div','chart-bar '+b.tone);bar.style.height=b.height+'%';bar.append(node('span','',String(b.value)));track.append(bar);bars.append(track);});
      column.append(bars,node('span','chart-label',row.label));return column;
    }));
    controls.querySelectorAll('button[data-series]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.series===mode)));
  }
  controls.addEventListener('click',event=>{const button=event.target.closest('button[data-series]'); if (button && Object.prototype.hasOwnProperty.call(SERIES,button.dataset.series)) render(button.dataset.series);});
  controls.hidden=false;
})(typeof window !== 'undefined' ? window : globalThis);
