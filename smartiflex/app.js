const deviceKinds = {"HEAT_PUMP": "Varmepumpe", "EV_CHARGER": "Elbillader", "OVEN": "Panelovn / elektrisk ovn", "WATER_HEATER": "Varmtvannsbereder", "UNDERFLOOR_HEATING": "Varmekabler / gulvvarme", "BATTERY": "Batteri", "HVAC": "Ventilasjon / kjøling", "SAUNA": "Badstue", "GENERIC_LOAD": "Annen styrbar last"};
const $ = s => document.querySelector(s);
const csrf = $('meta[name="csrf-token"]').content;
let openedDevice = null;
let recoveryPreview = null;
let snapshot = null, entities = [], step = 1, device = null, sensor = null, pending = false, editing = null;
const names = {switch:'Bryter', climate:'Termostat', number:'Tallstyring'};
const words = value => new Set(value.toLocaleLowerCase('nb-NO').replace(/[_.-]/g,' ').split(/\s+/).filter(w => w.length > 2 && !['sensor','switch','climate','number','power','effekt'].includes(w)));
function score(a,b) { const tokens=words(a.name+' '+a.entity_id); return [...words(b.name+' '+b.entity_id)].filter(w=>tokens.has(w)).length; }
function message(text, error=false) {
  if(snapshot?.storage_error&&!error)text='';
  const el=$(error?'#error':'#notice');
  if(el.textContent!==text)el.textContent=text;
  el.hidden=!text;
  if ($('#device-dialog').open) { const feedback=$('#dialog-feedback'); feedback.textContent=text; feedback.hidden=!text; feedback.className=error?'feedback-error':''; }
}
async function request(path,method='GET',body) {
  const r=await fetch('./'+path,{method,cache:'no-store',...(method==='GET'?{signal:AbortSignal.timeout(path.startsWith('sensor-insight')?20000:10000)}:{}),headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:body===undefined?undefined:JSON.stringify(body)});
  const data=await r.json().catch(()=>null);
  if(!r.ok) throw Error(typeof data?.detail==='string'?data.detail:'Dette gikk ikke. Prøv igjen.');
  return data;
}
function controls(){
  const disabled=pending||Boolean(snapshot?.storage_error);
  const confirmNew=!editing&&snapshot?.requires_new_confirmation===true;
  $('#new-device-note').hidden=$('#new-device-confirmation').hidden=!confirmNew;
  document.querySelectorAll('button').forEach(b=>b.disabled=disabled || b.dataset.unavailable==='true');
  $('#recover').disabled=pending||!recoveryPreview;
  $('#next').disabled=disabled || (step===1?!device:step===2?!sensor:!$('#confirm').checked||(confirmNew&&!$('#confirm-new').checked));
}
async function action(fn){
  if(pending||snapshot?.storage_error)return;
  ++refreshSequence; // Ignore an older poll that finishes during this action.
  pending=true;message('',true);message('');controls();
  try{await fn();}catch(e){message(e.message,true);}finally{pending=false;controls();}
}
function choice(item, group, checked, description, suggested, select) {
  const label=document.createElement('label');label.className='choice';
  const radio=document.createElement('input');radio.type='radio';radio.name=group;radio.value=item.entity_id;radio.checked=checked;
  const copy=document.createElement('span');copy.className='choice-text';
  const title=document.createElement('strong');title.textContent=item.name;
  const sub=document.createElement('small');sub.textContent=description;
  copy.append(title,sub);
  if(suggested){const tag=document.createElement('span');tag.className='suggestion';tag.textContent='Mulig match · sjekk at den tilhører enheten';copy.append(tag);}
  label.title=item.entity_id;
  radio.onchange=()=>{select(item);controls();};label.append(radio,copy);return label;
}
function drawChoices(){
  const deviceQuery=$('#device-search').value.toLocaleLowerCase('nb-NO');
  const sensorQuery=$('#sensor-search').value.toLocaleLowerCase('nb-NO');
  const used=new Set((snapshot?.bindings||[]).filter(b=>b.local_id!==editing?.local_id).flatMap(b=>[b.entity_id,b.power_entity]));
  const ds=entities.filter(e=>names[e.domain]&&!used.has(e.entity_id)&&(e.name+' '+e.entity_id).toLocaleLowerCase('nb-NO').includes(deviceQuery));
  $('#devices').replaceChildren(...ds.map(e=>choice(e,'device',device?.entity_id===e.entity_id,names[e.domain],false,item=>{if(device?.entity_id!==item.entity_id)sensor=null;device=item;})));
  const ss=entities.filter(e=>['W','kW'].includes(e.unit)&&!used.has(e.entity_id)&&(e.name+' '+e.entity_id).toLocaleLowerCase('nb-NO').includes(sensorQuery)).sort((a,b)=>(device?score(device,b)-score(device,a):0)||a.name.localeCompare(b.name,'nb'));
  $('#sensors').replaceChildren(...ss.map(e=>choice(e,'sensor',sensor?.entity_id===e.entity_id,e.power_w===null?'Ingen fersk måling akkurat nå':`${e.power_w.toLocaleString('nb-NO')} W · nylig målt`,device&&score(device,e)>=2,item=>{sensor=item;})));
  for(const [selector,list,text] of [['#devices',ds,'Ingen enheter passer søket. Prøv et annet navn.'],['#sensors',ss,'Ingen ledige effektmålinger funnet. Legg til en effektsensor i W eller kW i Home Assistant først, og prøv igjen.']]){if(!list.length){const p=document.createElement('p');p.className='empty';p.textContent=text;$(selector).append(p);}}
}
function showStep(next){
  if(next<3)$('#confirm-new').checked=false;
  if(editing?.recovery_hold&&next<3){
    $('#confirm').checked=false;
    $('#control-consent').checked=false;
  }
  step=next;for(let i=1;i<=3;i++){$('#step-'+i).hidden=i!==step;const item=$(`[data-step="${i}"]`);if(i===step)item.setAttribute('aria-current','step');else item.removeAttribute('aria-current');}
  $('#back').hidden=step===1;$('#next').textContent=step===3?(editing?.recovery_hold?'Godkjenn kobling':editing?'Lagre endringer':'Legg til enheten'):'Neste';$('#step-status').textContent=`Steg ${step} av 3`;
  if(step===2){$('#sensor-intro').textContent=`Du har valgt ${device.name}. Velg målingen som viser hvor mye strøm den bruker akkurat nå.`;drawChoices();}
  if(step===3){$('#review').replaceChildren();const title=document.createElement('strong');title.textContent=device.name;const p=document.createElement('p');p.textContent='Effektmåling: '+sensor.name;$('#review').append(title,p);}
  controls();$('#step-'+step+' h2').focus();
}
function syncPowerSlider(reset=false){
  const input=$('#power'), slider=$('#power-slider'), watts=input.valueAsNumber;
  const valid=Number.isInteger(watts)&&watts>=1&&watts<=1000000;
  const maximum=Math.min(1000000,Math.max(22000,reset?0:Number(slider.max),valid?Math.ceil(watts/1000)*1000:0));
  slider.max=String(maximum);
  slider.value=String(valid?watts:1);
  const text=valid?`${watts.toLocaleString('nb-NO')} W · ${(watts/1000).toLocaleString('nb-NO',{maximumFractionDigits:3})} kW`:'Velg maksimal effekt';
  $('#power-value').textContent=text;
  $('#power-range-max').textContent=`${(maximum/1000).toLocaleString('nb-NO')} kW`;
  slider.setAttribute('aria-valuetext',valid?text:'1 watt. Dra eller bruk piltastene for å velge effekt.');
}
function durationLabel(seconds){
  const hours=seconds/3600;
  return [1,2,3,4].includes(hours) ? (hours===1?'1 time':`${hours} timer`) : 'Ikke angitt';
}
async function start(binding=null){
  if(binding){
    binding=snapshot?.bindings.find(b=>b.local_id===binding.local_id);
    if(!snapshot?.paired||!binding||binding.registration_conflict||binding.recovery_unavailable)return;
  }
  await action(async()=>{
    $('#add').textContent='Henter enheter …';
    try{
      entities=await request('entities');editing=binding;device=null;sensor=null;
      $('#device-kind').value=binding&&deviceKinds[binding.kind]?binding.kind:'';
      $('#device-search').value='';$('#sensor-search').value='';
      $('#review-consent').hidden=!binding?.recovery_hold;
      $('#confirm').checked=!binding?.recovery_hold;
      $('#wizard').hidden=false;$('#control-consent').checked=false;
      if(binding){
        device=entities.find(e=>e.entity_id===binding.entity_id)||null;
        sensor=entities.find(e=>e.entity_id===binding.power_entity)||null;
        $('#control-consent').checked=!binding.recovery_hold&&!!binding.control_consent;$('#device-name').value=binding.name;$('#power').value=binding.estimated_w||'';
        $('#duration').value=String(binding.max_duration_seconds||3600);
        $('#power-help').textContent='Din oppgitte maksimale effekt. Endringer sendes automatisk til SMARTi Flex og NODES.';
      }else{$('#duration').value='3600';$('#power').value='';}
      syncPowerSlider(true);
      $('#edit-note').hidden=!binding||!!binding.recovery_hold;
      drawChoices();showStep(1);
      $('#wizard').scrollIntoView({behavior:'instant',block:'start'});
    }finally{$('#add').textContent='Legg til enhet ＋';}
  });
}
function close(){ $('#wizard').hidden=true;$('#add').focus(); }
const iconPaths = {
  HEAT_PUMP:'M12 12c-6-1-7-6-3-8 4-2 5 4 3 8Zm0 0c4-5 9-3 8 1-1 4-6 3-8-1Zm0 0c2 6-2 9-5 6-3-3 1-7 5-6Z',
  EV_CHARGER:'M4 15V9l2-4h12l2 4v6M4 10h16M6 15v3M18 15v3M7 13h1M16 13h1M13 7l-2 4h3l-2 4',
  WATER_HEATER:'M12 3s-7 8-7 12a7 7 0 0 0 14 0c0-4-7-12-7-12Z',
  OVEN:'M4 5h16v15H4ZM7 8h10M8 11v6M12 11v6M16 11v6',
  UNDERFLOOR_HEATING:'M3 7c3-4 3 4 6 0s3 4 6 0 3 4 6 0M3 12c3-4 3 4 6 0s3 4 6 0 3 4 6 0M3 17c3-4 3 4 6 0s3 4 6 0 3 4 6 0',
  BATTERY:'M3 7h16v10H3ZM22 10v4M11 9l-2 3h4l-2 3',
  HVAC:'M3 8h12a3 3 0 1 0-3-3M3 12h16a3 3 0 1 1-3 3M3 16h5',
  SAUNA:'M5 20h14M7 16c-5-5 5-5 0-11M12 16c-5-5 5-5 0-11M17 16c-5-5 5-5 0-11',
  GENERIC_LOAD:'M8 3v5M16 3v5M6 8h12v3a6 6 0 0 1-12 0ZM12 17v4'
};
function deviceIcon(kind){
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  for(const [key,value] of Object.entries({viewBox:'0 0 24 24',width:'28',height:'28',fill:'none',stroke:'currentColor','stroke-width':'1.6','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'}))svg.setAttribute(key,value);
  const path=document.createElementNS(svg.namespaceURI,'path');path.setAttribute('d',iconPaths[kind]||iconPaths.GENERIC_LOAD);svg.append(path);return svg;
}
function hideDevice(){ $('#device-dialog').close(); }
$('#dialog-close').onclick=hideDevice;
$('#device-dialog').addEventListener('close',()=>{const id=openedDevice;openedDevice=null;[...document.querySelectorAll('.device-tile')].find(el=>el.dataset.id===id)?.focus();});
function renderBindings(){
  const focusedTile=document.activeElement?.classList.contains('device-tile')?document.activeElement.dataset.id:null;
  const bindings=snapshot.bindings;
  $('#count').textContent=`${bindings.length} ${bindings.length===1?'enhet':'enheter'}`;
  $('#bindings').replaceChildren();
  if(!bindings.length){const p=document.createElement('p');p.className='empty';p.textContent='Ingen enheter lagt til ennå. Start med én du kjenner godt.';$('#bindings').append(p);}
  if(openedDevice&&!bindings.some(b=>b.local_id===openedDevice))hideDevice();
  for(const b of bindings){
    const row=document.createElement('div');row.className='binding';
    const copy=document.createElement('div');
    const name=document.createElement('strong');name.textContent=b.name;
    const status=document.createElement('small');status.textContent=b.pending_remove?'Fjerning venter på synkronisering':b.portal_measurements_paused?'Måledeling pauset i SMARTi Flex':b.local_enabled?(b.device_id?'Koblet til SMARTi · deler målinger':'Venter på synkronisering med SMARTi'):'Deling pauset lokalt';
    const duration=document.createElement('small');duration.textContent=`Maksimal utkobling: ${durationLabel(b.max_duration_seconds)}. Samtykket er felles med SMARTi Flex.`;
    const diagnostic=document.createElement('small');diagnostic.textContent=b.measurement_status||'Venter på første måling.';
    const reading=document.createElement('small');reading.textContent=b.last_observed_at?`${b.last_power_w} W · målt ${new Date(b.last_observed_at).toLocaleString('nb-NO')}`:'';
    const raw=document.createElement('small');raw.textContent=b.sensor_state!==undefined?`Sist rapportert av Home Assistant: ${b.sensor_state} ${b.sensor_unit||''} · ${b.sensor_observed_at?new Date(b.sensor_observed_at).toLocaleString('nb-NO'):'ukjent tidspunkt'}`:'';
    const changed=document.createElement('small');changed.textContent=b.sensor_value_changed_at?`Verdien endret seg sist ${new Date(b.sensor_value_changed_at).toLocaleString('nb-NO')}`:'';
    const cadence=document.createElement('small');cadence.textContent=`Automatisk rapportering · ${{periodic:'gjentatte rapporter registrert',on_change:'rapporter ved verdiendring registrert'}[b.detected_reporting_mode]||'observerer sensorens oppdateringer'}`;
    const rating=b.recovery_hold&&Number.isInteger(b.estimated_w)&&b.estimated_w>0?' · '+b.estimated_w.toLocaleString('nb-NO')+' W':'';
    const category=document.createElement('small');category.textContent=(deviceKinds[b.kind]||'Velg enhetstype når du redigerer koblingen')+rating;
    const actual=document.createElement('small');actual.textContent=haStatus(b.ha_status);
    if(b.recovery_hold){
      const entity=document.createElement('small');entity.textContent=b.entity_id?'Enhet · '+b.entity_id:'Velg enheten i Home Assistant.';
      const power=document.createElement('small');power.textContent=b.power_entity?'Effektmåling · '+b.power_entity:'Velg effektmålingen som tilhører enheten.';
      copy.append(name,category,entity,power);
    }else if(b.registration_conflict){
      copy.append(name,category);
    }else copy.append(name,category,status,actual,duration,diagnostic,reading,raw,changed,cadence);
    const control=(snapshot.controls||[]).find(c=>c.local_id===b.local_id);
    const marketActive=!b.recovery_hold&&control?.market_active===true && Date.parse(control.expires_at)>Date.now();
    const marketLabel='Styres nå av fleksmarkedet';
    const controlStatus=document.createElement('small');controlStatus.className='control-status';
    controlStatus.textContent=control?.error || (control?`Styring pågår · tilbake senest ${new Date(control.expires_at).toLocaleTimeString('nb-NO')}`:['switch','climate'].includes(b.entity_id?.split('.')[0])?'Styring følger tillatelsene i SMARTi Flex. Tidligere tilstand gjenopprettes ved slutt.':'Styring av denne enhetstypen støttes ikke ennå. Målinger deles.');
    if(marketActive)controlStatus.textContent=`${marketLabel} · holdes avslått til ${new Date(control.expires_at).toLocaleTimeString('nb-NO',{hour:'2-digit',minute:'2-digit'})}. Tidligere tilstand gjenopprettes etterpå.`;
    if(control?.error){
      controlStatus.classList.add('control-fault');
      if(control.restore_attempts)controlStatus.textContent+=` · ${control.restore_attempts} tilbakeføringsforsøk`;
      if(control.restore_next_attempt_at)controlStatus.textContent+=` · neste kontroll ${new Date(control.restore_next_attempt_at).toLocaleTimeString('nb-NO')}`;
    }
    if((!b.recovery_hold&&!b.registration_conflict)||control?.error)copy.append(controlStatus);
    const actions=document.createElement('div');actions.className='binding-actions';
    const remove=document.createElement('button');remove.className='quiet';remove.textContent=b.pending_remove?'Fjerning venter på forbindelse':'Fjern enhet';remove.dataset.unavailable=String(!!b.pending_remove);
    remove.onclick=()=>{if(confirm(`Fjerne ${b.name} fra SMARTi Flex-appen? Måledeling og styring stoppes. Enheten i Home Assistant og tidligere historikk beholdes.`))void action(async()=>{await request('bindings/'+b.local_id+'/remove','POST');await refresh();message('Enheten er stoppet lokalt. Frakoblingen synkroniseres med SMARTi Flex.');});};
    const edit=document.createElement('button');edit.textContent=b.recovery_hold?'Kontroller kobling':'Endre enhet og effektsensor';
    edit.onclick=()=>{hideDevice();return start(b);};
    if(!b.recovery_hold&&!b.registration_conflict){
      const permissionButton=document.createElement('button');permissionButton.className='quiet';
      permissionButton.textContent=b.control_consent?'Trekk tilbake styringstillatelse':'Gi tillatelse til styring';
      permissionButton.dataset.unavailable=String(!b.device_id||!!b.pending_remove);
      permissionButton.disabled=permissionButton.dataset.unavailable==='true';
      permissionButton.onclick=()=>{
        const current=snapshot.bindings.find(item=>item.local_id===b.local_id);
        if(!snapshot.paired||!current?.device_id||current.recovery_hold||current.pending_remove||current.control_consent!==b.control_consent)return;
        void action(async()=>{await request('bindings/'+b.local_id+'/control','POST',{enabled:!b.control_consent});await refresh();message('Tillatelsen er lagret. Synkroniseringsstatus vises på enheten.');});
      };
      actions.append(permissionButton);
    }
    if(b.registration_conflict){
      remove.textContent='Forkast lokal kopi';
      remove.onclick=()=>{
        if(confirm('Forkaste den uregistrerte kopien? Den eksisterende SMARTi-enheten og historikken beholdes.')){
          void action(async()=>{await request('bindings/'+b.local_id+'/remove','POST');await refresh();message('Kopien er fjernet. Åpne den eksisterende enheten og velg «Kontroller kobling».');});
        }
      };
    }else if(b.recovery_hold){
      remove.textContent='Forkast lokal kobling';
      remove.dataset.unavailable=String(!!b.needs_sync);
      remove.onclick=()=>{
        if(confirm('Forkaste denne lokale koblingen? Enheten i Home Assistant og oppføringen i SMARTi Flex beholdes.')){
          void action(async()=>{await request('bindings/'+b.local_id+'/remove?discard_recovery=true','POST');await refresh();message('Den lokale koblingen er forkastet.');});
        }
      };
    }
    if(!b.registration_conflict&&!b.recovery_unavailable)actions.append(edit);
    actions.append(remove);
    row.append(copy,actions);
    const tile=document.createElement('button');tile.className='device-tile control-ring';const shared=controlState(b);tile.dataset.control=shared.color;tile.dataset.id=b.local_id;tile.setAttribute('aria-haspopup','dialog');tile.setAttribute('aria-label',b.name+' – åpne innstillinger');
    if(marketActive){tile.classList.add('market-controlling');tile.dataset.control='green';tile.setAttribute('aria-label',b.name+' – '+marketLabel+' – åpne innstillinger');}
    const top=document.createElement('span');top.className='device-tile-top';const arrow=document.createElement('span');arrow.textContent='↗';arrow.setAttribute('aria-hidden','true');top.append(deviceIcon(b.kind),arrow);
    const kind=document.createElement('span');kind.className='device-tile-kind';kind.textContent=(deviceKinds[b.kind]||'Enhet')+rating;
    const title=document.createElement('strong');title.className='device-tile-name';title.textContent=b.name;
    const state=document.createElement('span');state.className='device-tile-status';
    const recentUpload=b.last_upload_at && Date.now()-Date.parse(b.last_upload_at)<120000;
    state.textContent='● '+shared.label;state.title=shared.reason;copy.append(Object.assign(document.createElement('p'),{textContent:shared.reason}));
    if(marketActive){state.textContent='● '+marketLabel;state.classList.add('market-active-label');state.title=controlStatus.textContent;}
    const bottom=document.createElement('span');bottom.className='device-tile-bottom';
    const power=document.createElement('span');const label=document.createElement('small');label.textContent='Siste kjente effekt';const value=document.createElement('strong');value.textContent=typeof b.last_power_w==='number'&&Number.isFinite(b.last_power_w)?(b.last_power_w/1000).toLocaleString('nb-NO',{maximumFractionDigits:3})+' kW':'–';power.append(label,value);
    const hint=document.createElement('span');hint.className='device-tile-hint';hint.textContent=b.recovery_hold&&!b.recovery_unavailable?'Kontroller kobling':'Innstillinger';
    if(!b.recovery_hold)bottom.append(power);
    bottom.append(hint);tile.append(top,kind,title,state,Object.assign(document.createElement('small'),{textContent:shared.reason}));
    if(!b.recovery_hold)tile.append(actual.cloneNode(true));
    tile.append(bottom);
    if(marketActive){const until=document.createElement('span');until.className='market-until';until.textContent='Holdes avslått til '+new Date(control.expires_at).toLocaleTimeString('nb-NO',{hour:'2-digit',minute:'2-digit'});tile.insertBefore(until,bottom);}
    tile.onclick=()=>{openedDevice=b.local_id;$('#dialog-feedback').hidden=true;$('#device-dialog-title').textContent=b.name;$('#device-details').replaceChildren(row);$('#device-dialog').showModal();};
    $('#bindings').append(tile);
    if(focusedTile===b.local_id)tile.focus();
    if(openedDevice===b.local_id){
      // Preserve keyboard focus across the periodic status refresh.
      const buttons=[...$('#device-details').querySelectorAll('button')];const focused=buttons.indexOf(document.activeElement);
      $('#device-dialog-title').textContent=b.name;$('#device-details').replaceChildren(row);
      if(focused>=0)row.querySelectorAll('button')[focused]?.focus();
    }
  }
}
let refreshSequence=0;
function executionNoticeItems(state,now=Date.now()){
  if(!state?.paired || !Array.isArray(state.execution_notifications))return [];
  const age=now-Date.parse(state.execution_notifications_checked_at);
  const fresh=state.execution_notifications_available!==false && state.connection==='ONLINE' && age>=-10000 && age<=45000;
  const seen=new Set();
  return state.execution_notifications.filter(item=>item&&typeof item.id==='string'&&item.id&&typeof item.title==='string'&&item.title&&typeof item.message==='string'&&item.message&&!seen.has(item.id)&&seen.add(item.id)).slice(0,20).map(item=>{
    const current=fresh&&(!['ACTIVE','AWAITING_ACK','UPCOMING'].includes(item.state)||Date.parse(item.period_to)>now);
    return {...item,current,title:(current?'':'Sist kjent: ')+item.title,
      devices:Array.isArray(item.devices)?item.devices.filter(d=>typeof d?.device_name==='string').map(d=>d.device_name).join(' · '):''};
  });
}
let executionNoticeSignature='';
let executionNoticeFetchFailed=false;
function renderExecutionNotices(){
  const rows=executionNoticeItems(executionNoticeFetchFailed?{...snapshot,connection:'OFFLINE'}:snapshot);
  const unavailable=snapshot?.paired&&snapshot.execution_notifications_available===false;
  const container=$('#execution-notifications');container.hidden=!rows.length&&!unavailable;
  const signature=JSON.stringify([rows,Boolean(unavailable)]);
  if(signature===executionNoticeSignature)return;
  executionNoticeSignature=signature;
  const list=$('#execution-notifications-list');list.replaceChildren();
  if(unavailable){const warning=document.createElement('p');warning.textContent='Status kan ikke oppdateres. Hendelser som eventuelt vises nedenfor, er sist kjente status. Prøver igjen automatisk.';list.append(warning);}
  const format=value=>{const date=new Date(value);return Number.isFinite(date.getTime())?date.toLocaleString('nb-NO',{timeZone:'Europe/Oslo',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):'Tidspunkt ikke oppgitt';};
  for(const item of rows){
    const article=document.createElement('article');article.className='execution-notice';article.dataset.incident=String(item.incident===true);
    const title=document.createElement('h3');title.textContent=item.title;
    const message=document.createElement('p');message.textContent=item.message;
    const devices=document.createElement('p');devices.className='execution-notice-meta';devices.textContent=item.devices;
    const period=document.createElement('p');period.className='execution-notice-meta';period.textContent=`${format(item.period_from)} – ${format(item.period_to)} · norsk tid`;
    article.append(title,message);if(item.devices)article.append(devices);article.append(period);
    if(!item.current){const stale=document.createElement('p');stale.className='execution-notice-meta';stale.textContent='Oppdater før du bruker dette som gjeldende styringsstatus.';article.append(stale);}
    list.append(article);
  }
}
function renderRecovery(){
  const diagnostic=snapshot.storage_diagnostic||'';
  if($('#storage-diagnostic').textContent!==diagnostic)$('#storage-diagnostic').textContent=diagnostic;
  $('#storage-diagnostic').hidden=!diagnostic;
  const offer=snapshot.storage_error&&snapshot.recovery;
  const available=typeof offer?.key==='string'&&offer.key&&Array.isArray(offer.devices)&&offer.devices.length;
  $('#recovery').hidden=!available;
  if(!available){
    recoveryPreview=null;
    $('#recover').onclick=null;
    $('#recovery-devices').replaceChildren();
    $('#recovery-feedback').hidden=true;
    return;
  }
  if(recoveryPreview?.key===offer.key)return;
  if(recoveryPreview||$('#recovery-feedback').dataset.retry==='true')$('#recovery-feedback').hidden=true;
  recoveryPreview=offer;
  $('#recovery-partial').hidden=!offer.partial;
  $('#recovery-devices').replaceChildren(...offer.devices.map(item=>{
    const row=document.createElement('li');
    const name=document.createElement('strong');name.textContent=item.name;
    const entity=document.createElement('small');entity.textContent='Enhet · '+item.entity_id;
    const power=document.createElement('small');power.textContent='Effektmåling · '+item.power_entity;
    row.append(name,entity,power);
    return row;
  }));
  $('#recover').onclick=()=>recoverDevices(offer);
}
async function recoverDevices(offer){
  if(pending||offer!==recoveryPreview||!snapshot?.storage_error)return;
  const warning=offer.partial?'Oppsettet er ufullstendig. ':'';
  if(!confirm(warning+'Gjenopprette koblingene i listen? Originalfilen beholdes. Du må koble til samme hjem med en ny kode og godkjenne hver kobling før måledeling eller styring kan starte.'))return;
  if(offer!==recoveryPreview||pending)return;
  ++refreshSequence;
  pending=true;
  recoveryPreview=null;
  controls();
  const feedback=$('#recovery-feedback');
  feedback.hidden=true;
  feedback.dataset.retry='false';
  $('#recover').textContent='Gjenoppretter …';
  let saved=false;
  try{
    await request('recover','POST',{key:offer.key});
    saved=true;
    await refresh();
  }catch(error){
    feedback.textContent=saved?'Koblingene er lagret. Venter på oppdatert status.':error.message;
    feedback.dataset.retry=String(saved);
    feedback.hidden=false;
  }finally{
    pending=false;
    $('#recover').textContent='Gjenopprett enhetskoblinger';
    controls();
  }
}
function showStorageError(){
  $('#setup').hidden=true;
  $('#connected').hidden=true;
  $('#wizard').hidden=true;
  if($('#device-dialog').open)hideDevice();
  openedDevice=editing=device=sensor=null;
  entities=[];step=1;
  $('#bindings').replaceChildren();
  $('#device-details').replaceChildren();
  renderExecutionNotices();
  message('');
  const warning=snapshot.error||'Kan ikke lese oppsettet. Gjenopprett SMARTi Flex-appen fra en fungerende sikkerhetskopi i Home Assistant.';
  const faults=(snapshot.controls||[]).map(c=>c.error).filter(Boolean);
  message([...new Set([warning,...faults])].join(' '),true);
  controls();
}
async function refresh(){
  const sequence=++refreshSequence;
  const latest=await request('status');
  if(sequence!==refreshSequence)return;
  const wasBlocked=snapshot?.storage_error;
  snapshot=latest;
  $('#loading').hidden=true;
  renderRecovery();
  $('#storage-recovered').hidden=Boolean(snapshot.storage_error)||!snapshot.storage_recovered;
  if(snapshot.storage_error)return showStorageError();
  if(wasBlocked)message('',true);
  const needsReview=snapshot.bindings.some(b=>b.recovery_hold);
  $('#review-hint').hidden=!snapshot.paired||!snapshot.bindings.some(b=>b.recovery_hold&&!b.needs_sync&&!b.pending_remove);
  $('#retained-devices').hidden=snapshot.paired||!snapshot.bindings.length;
  $('#retained-devices').textContent=needsReview?
    'Enhetskoblingene er gjenopprettet. Hent en ny engangskode for samme hjem på Min side. Etter tilkobling må du kontrollere hver kobling før måledeling og eventuell styring kan starte.':
    `Oppsettet for ${snapshot.bindings.length} enheter er bevart. Koble til samme anlegg i SMARTi-portalen for å gjenoppta tilkoblingen.`;
  $('#setup').hidden=snapshot.paired;$('#connected').hidden=!snapshot.paired;
  if(editing&&!$('#wizard').hidden&&(!snapshot.paired||!snapshot.bindings.some(b=>b.local_id===editing.local_id&&!b.registration_conflict&&!b.recovery_unavailable&&b.recovery_version===editing.recovery_version&&!!b.recovery_hold===!!editing.recovery_hold))){
    $('#wizard').hidden=true;
    editing=device=sensor=null;
  }
  const online=snapshot.connection==='ONLINE'&&Date.now()-Date.parse(snapshot.last_sync)<45000;
  const limited=snapshot.bindings.some(b=>controlState(b).color!=='green');
  const heading=document.createElement('strong');heading.textContent=online?(limited?'SMARTi Flex – Begrenset tilkobling':'SMARTi Flex – Tilkoblet'):'SMARTi Flex – Frakoblet';const detail=document.createElement('span');detail.textContent=online?(limited?'Én eller flere enheter kan ikke styres.':'Alle systemer fungerer normalt.'):'Ingen forbindelse til SMARTi Flex.';$('#connection').replaceChildren(heading,detail);
  $('#connection').dataset.control=online?(limited?'orange':'green'):'red';
  executionNoticeFetchFailed=false;
  $('#server-address').textContent=snapshot.cloud_url||'';renderBindings();renderExecutionNotices();const fault=(snapshot.controls||[]).find(c=>c.error);if(fault)message(fault.error,true);else if(snapshot.error)message(snapshot.error,true);controls();
}
$('#add').onclick=()=>start();$('#cancel').onclick=close;$('#back').onclick=()=>showStep(step-1);
$('#device-search').oninput=drawChoices;$('#sensor-search').oninput=drawChoices;$('#confirm').onchange=$('#confirm-new').onchange=controls;
$('#power').oninput=()=>syncPowerSlider();
$('#power-slider').oninput=()=>{$('#power').value=$('#power-slider').value;syncPowerSlider();};
$('#next').onclick=()=>{
  if(pending||snapshot?.storage_error||$('#wizard').hidden||$('#next').disabled)return;
  if(step===1){showStep(2);return;}
  if(step===2){
    void action(async()=>{
      if(!editing)$('#device-name').value=device.name===device.entity_id?'':device.name;
      const selected=sensor.entity_id;
      $('#power-help').textContent='Henter effektforslag fra sensorhistorikken …';
      let insight;
      try{insight=await request('sensor-insight?entity_id='+encodeURIComponent(selected));}
      catch{insight={suggested_w:null,message:'Historikken er ikke tilgjengelig. Oppgi maksimal effekt manuelt.'};}
      if(sensor?.entity_id!==selected)return;
      // Keep an existing confirmed rating unless the user selected another sensor.
      if(!editing || (editing.power_entity&&editing.power_entity!==selected) || !editing.estimated_w)$('#power').value=insight.suggested_w||'';
      syncPowerSlider(true);
      $('#power-help').textContent=insight.message+(insight.suggested_w?` Forslag: ${insight.suggested_w} W (${insight.periods} døgn med historikk).`:'');
      showStep(3);
    });return;
  }
  const name=$('#device-name'),power=$('#power');if(!name.reportValidity()||!$('#device-kind').reportValidity()||!power.reportValidity()||!$('#duration').reportValidity())return;
  if(!name.value.trim()){message('Gi enheten et navn.',true);name.focus();return;}
  if(editing?.recovery_hold&&!$('#confirm').checked)return;
  const confirmation=editing?.recovery_hold?{confirm_recovery:true,recovery_version:editing.recovery_version}:
    !editing&&snapshot?.requires_new_confirmation?{confirmed_new:$('#confirm-new').checked}:{};
  if(confirmation.confirmed_new===false)return;
  void action(async()=>{
    const id=editing?.local_id;
    await request(editing?'bindings/'+id+'/edit':'bindings','POST',{entity_id:device.entity_id,power_entity:sensor.entity_id,name:name.value.trim(),kind:$('#device-kind').value,estimated_w:Number(power.value)||0,max_duration_seconds:Number($('#duration').value),control_consent:$('#control-consent').checked,...confirmation});
    close();await refresh();
    const saved=snapshot.bindings.find(b=>id?b.local_id===id:b.entity_id===device.entity_id);
    if(saved?.registration_conflict||saved?.recovery_conflict||saved?.recovery_unavailable)return message(controlState(saved).reason,true);
    message(`${name.value.trim()} er ${id?'oppdatert':'lagt til'}. Tillatelsen synkroniseres automatisk med SMARTi Flex.`);
  });
};
$('#pair').onsubmit=e=>{e.preventDefault();const form=e.currentTarget;void action(async()=>{await request('pair','POST',Object.fromEntries(new FormData(form)));form.reset();await refresh();message(snapshot.bindings.some(b=>b.recovery_hold)?'Du er koblet til igjen. Kontroller de gjenopprettede koblingene.':snapshot.bindings.length?'Du er koblet til igjen. Enhetene og oppsettet er bevart. Kontroller styringstillatelsene.':'Du er koblet til. Legg til den første enheten din.');});};
$('#disconnect').onclick=()=>{if(confirm('Koble fra SMARTi Flex? Måledeling og styring stoppes. Enhetene og oppsettet beholdes når du kobler til samme anlegg igjen. Trekk også tilbake tilgangen i SMARTi-portalen.'))void action(async()=>{await request('disconnect','POST');close();await refresh();});};
void refresh().catch(e=>{message(e.message,true);$('#loading').textContent='Kunne ikke hente status. Last siden på nytt.';});
let autoRefreshing=false;
async function updateVisibleStatus(){
  if(!document.hidden)renderExecutionNotices();
  if(pending||document.hidden||autoRefreshing)return;
  autoRefreshing=true;
  try {
    await refresh();
    if($('#error').textContent==='Kunne ikke oppdatere status. Prøver igjen automatisk.')message('',true);
  }
  catch {
    executionNoticeFetchFailed=true;renderExecutionNotices();
    if(!snapshot?.storage_error)message('Kunne ikke oppdatere status. Prøver igjen automatisk.',true);
    else if(recoveryPreview){
      recoveryPreview=null;controls();
      $('#recovery-feedback').textContent='Kunne ikke oppdatere listen. Prøver igjen automatisk.';
      $('#recovery-feedback').dataset.retry='true';
      $('#recovery-feedback').hidden=false;
    }
  }
  finally { autoRefreshing=false; }
}
setInterval(()=>void updateVisibleStatus(),3000);
document.addEventListener('visibilitychange',()=>void updateVisibleStatus());
window.addEventListener('focus',()=>void updateVisibleStatus());
window.addEventListener('online',()=>void updateVisibleStatus());

function haStatus(status){
  if(!status)return 'Enhetsstatus venter på Home Assistant';
  const labels={on:'På',off:'Av',heat:'Varmemodus',cool:'Kjølemodus',heating:'Varmer',cooling:'Kjøler',idle:'Hviler',auto:'Automatisk',unavailable:'Utilgjengelig',unknown:'Ukjent'};
  const value=status.state==='off'?'off':status.action||status.state;
  return (Date.now()-Date.parse(status.checked_at)>90000?'Sist kjent: ':'Status: ')+(labels[value]||value);
}

function controlState(b){
  if(b.registration_conflict)return {color:'orange',label:'Mulig kopi',reason:'Enheten finnes kanskje allerede. Forkast den lokale kopien og kontroller koblingen på den eksisterende enheten. Er det en annen enhet, velg «Legg til enhet» etterpå.'};
  if(b.recovery_unavailable)return {color:'orange',label:'Utilgjengelig',reason:'Enheten er ikke lenger tilgjengelig i SMARTi Flex. Måledeling og styring er av.'};
  if(b.recovery_conflict)return {color:'orange',label:'Kontroller på nytt',reason:'Enheten er endret eller under styring. Måledeling og styring er av. Kontroller koblingen på nytt når styringen er ferdig.'};
  if(b.recovery_hold&&b.pending_remove)return {color:'orange',label:'Fjerning venter på forbindelse',reason:'Måledeling og styring er av.'};
  if(b.recovery_hold&&b.needs_sync)return {color:'orange',label:'Venter på synkronisering',reason:'Måledeling og styring er av mens SMARTi Flex kontrollerer koblingen.'};
  if(b.recovery_hold)return {color:'orange',label:'Må kontrolleres',reason:'Måledeling og styring er av. Kontroller enheten og effektmålingen før du godkjenner koblingen.'};
  if(b.consent_error)return {color:'orange',label:'Samtykke må bekreftes',reason:b.consent_error};
  if(b.pending_consent)return {color:b.pending_consent.enabled?'orange':'red',label:b.pending_consent.enabled?'Godkjent i HA · synkroniserer':'Styring stoppet lokalt',reason:'Valget er lagret i HA og sendes automatisk til SMARTi. Ingen ekstra godkjenning i portalen er nødvendig.'};
  if(snapshot.connection!=='ONLINE'||!snapshot.last_sync||Date.now()-Date.parse(snapshot.last_sync)>45000)return {color:'red',label:'Frakoblet',reason:'Ingen fersk forbindelse til SMARTi Flex.'};
  if(b.needs_sync||!b.device_id)return {color:'orange',label:'Venter på synkronisering',reason:'Enheten registreres hos SMARTi Flex.'};
  return b.control_status||{color:'orange',label:'Venter på styringsstatus',reason:'Kontroller at SMARTi-serveren er oppdatert.'};
}
