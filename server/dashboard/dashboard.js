// FastAPI 화면에서는 같은 서버를 사용합니다. 파일을 직접 열어도 로컬 API를 조회합니다.
const API_BASE = location.protocol !== "file:" && location.pathname.startsWith("/dashboard")
    ? location.origin : "http://127.0.0.1:8000";
const $ = id => document.getElementById(id);
let selectedDeviceId = "", selectedShipmentId = "";

// Keep existing section URLs usable when opening links or using Back.
const menuLinks = [...document.querySelectorAll(".viewer-nav a")];
function showMenuPage() {
    const target = document.getElementById(location.hash.slice(1));
    const section = target?.closest("main > section");
    const page = section?.id === "server-summary" ? "overview" : section?.id || "shipments";
    for (const panel of document.querySelectorAll("main > section")) {
        panel.hidden = panel.id !== page && !(panel.id === "server-summary" && page === "overview");
    }
    for (const link of menuLinks) {
        if (link.hash === "#" + page) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
    }
}
showMenuPage();
window.addEventListener("hashchange", showMenuPage);
let dashboardGeneration = 0;
const display = value => value == null || value === "" ? "—" : String(value);
const temperature = value => value == null || !Number.isFinite(Number(value)) ? "—" : Number(value).toFixed(1) + " ℃";
const dateTime = value => value ? String(value).replace("T", " ").replace(/\.\d+/, "") : "—";
const stateLabels = { SENT: "허브 배정 완료 · 출하 대기", CREATED: "생성 완료", UNKNOWN: "통신 상태 미판정", DISCOVERED: "허브에서 발견", UNINTERPRETED: "상태값 미해석", LIMITS_UNSET: "허용 온도 미등록", RECEIVING: "기록 수집 중",  ONLINE: "연결됨", OFFLINE: "통신 끊김", NORMAL: "정상", EXCURSION: "이탈 중", NO_DATA: "데이터 없음", IN_TRANSIT: "운송 중", ARRIVED: "입고 확인 · 기록 수집 중", DELIVERED: "배송완료", COMPLETED: "배송완료", PENDING: "대기 중", CANCELLED: "취소" };
const statusLabel = value => Object.hasOwn(stateLabels, value) ? stateLabels[value] : display(value);
function setText(id, value) { $(id).textContent = display(value); }
function setStatus(id, value) {
    const element = $(id);
    element.classList.remove("online", "offline", "state-normal", "state-excursion", "state-offline", "state-nodata");
    element.textContent = statusLabel(value);
    const classes = { ONLINE: "online", OFFLINE: "offline", NORMAL: "state-normal", EXCURSION: "state-excursion", NO_DATA: "state-nodata" };
    if (Object.hasOwn(classes, value)) element.classList.add(classes[value]);
}
async function fetchJSON(path, signal) {
    const controller = new AbortController();
    const cancel = () => controller.abort();
    if (signal?.aborted) controller.abort();
    else signal?.addEventListener("abort", cancel, { once: true });
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; controller.abort(); }, 10000);
    try {
        const response = await fetch(API_BASE + path, { signal: controller.signal, cache: "no-store" });
        let data;
        try { data = await response.json(); }
        catch (error) {
            if (controller.signal.aborted) throw error;
            throw new Error("서버 응답 형식을 확인할 수 없습니다.");
        }
        if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "조회 요청을 확인해주세요. (" + response.status + ")");
        return data;
    } catch (error) {
        if (timedOut) throw new Error("응답이 늦어지고 있습니다. 잠시 후 다시 조회해주세요.");
        if (error instanceof TypeError) throw new Error("서버에 연결할 수 없습니다. FastAPI 실행 상태를 확인해주세요.");
        throw error;
    } finally { clearTimeout(timer); signal?.removeEventListener("abort", cancel); }
}
// 그래프 라이브러리를 불러오지 못해도 목록 조회는 계속 동작합니다.
let tempChart = null;
try {
    if (typeof Chart !== "undefined") tempChart = new Chart($("tempChart").getContext("2d"), {
        type: "line",
        data: { labels: [], datasets: [{ label: "온도 (℃)", data: [], borderColor: "#1b5ab7", borderWidth: 2, tension: 0.3 }] },
        options: { responsive: true, scales: { y: { suggestedMin: 0, suggestedMax: 10 } } }
    });
} catch (error) { console.error("그래프 초기화 실패", error); }
function renderDevice(data) {
    setText("device-detail-title", "장치 상세 · " + display(data.device_id));
    for (const [id, key] of [["device-id", "device_id"], ["serial-number", "serial_number"], ["firmware-version", "firmware_version"], ["battery", "battery"]]) setText(id, data[key]);
    setText("last-seen", dateTime(data.last_seen)); setStatus("device-status", data.status);
}
// Open the form editor first; creating a saved preview remains a same-origin POST.
function configureCertificateForm(form, shipmentId) {
    let shipmentInput = form.querySelector('input[name="shipment_id"]');
    if (!shipmentInput) {
        shipmentInput = document.createElement("input");
        shipmentInput.type = "hidden";
        shipmentInput.name = "shipment_id";
        form.append(shipmentInput);
    }
    form.method = "get";
    form.action = API_BASE + "/dashboard/certificate";
    shipmentInput.value = shipmentId;
    shipmentInput.disabled = false;
}

function renderShipment(data) {
    const certificateLink = $("shipment-certificate");
    configureCertificateForm(certificateLink, selectedShipmentId);
    certificateLink.setAttribute("aria-label", selectedShipmentId + " 출하증명서 미리보기 · 인쇄");
    setText("shipment-detail-title", data.tracking_number ? "송장 · " + data.tracking_number : "배송 상세");
    for (const [id, key] of [["shipment-id", "shipment_id"], ["tracking-number", "tracking_number"], ["product-name", "product_name"], ["origin", "origin"], ["destination", "destination"]]) setText(id, data[key]);
    setText("allowed-temp", data.min_temp == null || data.max_temp == null ? "—" : temperature(data.min_temp) + " ~ " + temperature(data.max_temp));
    setText("overview-selection", "조회 중인 송장 · " + display(data.tracking_number || data.shipment_id));
    setText("ended-at", dateTime(data.ended_at)); setText("started-at", dateTime(data.started_at)); setText("shipment-status", statusLabel(data.status));
}
async function loadCurrentData() {
    const generation = dashboardGeneration, id = selectedShipmentId;
    const data = await fetchJSON("/api/current?shipment_id=" + encodeURIComponent(id));
    if (generation !== dashboardGeneration) return;
    setText("current-temp", temperature(data.temperature));
    setText("latest-reading-info", data.device_id ? "장치 " + data.device_id + " · 수신 " + dateTime(data.last_seen) : "선택한 배송의 측정 데이터가 없습니다.");
}
async function loadStatistics() {
    const generation = dashboardGeneration, id = selectedShipmentId;
    const data = await fetchJSON("/api/statistics/" + encodeURIComponent(id));
    if (generation !== dashboardGeneration) return;
    for (const [id, key] of [["max-temp", "max"], ["min-temp", "min"], ["avg-temp", "avg"]]) setText(id, temperature(data[key]));
    setText("chart-allowed-temp", data.allowed_min == null || data.allowed_max == null ? "—" : temperature(data.allowed_min) + " ~ " + temperature(data.allowed_max));
}
async function loadTemperatureHistory() {
    if (!tempChart) return;
    const generation = dashboardGeneration, id = selectedShipmentId;
    const data = await fetchJSON("/api/history?shipment_id=" + encodeURIComponent(id));
    if (generation !== dashboardGeneration) return;
    if (!Array.isArray(data)) throw new Error("온도 기록 응답을 확인해주세요.");
    tempChart.data.labels = data.map(item => item.time);
    tempChart.data.datasets[0].data = data.map(item => item.temperature == null ? null : Number(item.temperature));
    tempChart.update("none");
}
async function loadDeviceInfo() {
    const id = selectedDeviceId, data = await fetchJSON("/api/device/" + encodeURIComponent(id));
    if (id !== selectedDeviceId) return;
    if (!data.device_id) throw new Error(data.message || "장치 정보를 찾을 수 없습니다.");
    renderDevice(data);
}
async function loadShipmentInfo() {
    const generation = dashboardGeneration, id = selectedShipmentId;
    const data = await fetchJSON("/api/shipment/" + encodeURIComponent(id));
    if (generation !== dashboardGeneration) return;
    if (!data.shipment_id) throw new Error(data.message || "배송 정보를 찾을 수 없습니다.");
    renderShipment(data);
    loadShipmentAssignment();
    loadShipmentArrival();
    if (certificateHistoryShipment !== selectedShipmentId) loadCertificateHistory(1);
}
async function loadExcursionInfo() {
    const generation = dashboardGeneration, id = selectedShipmentId;
    const data = await fetchJSON("/api/excursions/" + encodeURIComponent(id));
    if (generation !== dashboardGeneration) return;
    for (const [id, key, unit] of [["excursion-count", "event_count", " 회"], ["excursion-time", "total_minutes", " 분"], ["current-excursion-time", "current_excursion_minutes", " 분"]]) setText(id, data[key] == null ? "—" : data[key] + unit);
    setStatus("temperature-state", data.current_state || "NO_DATA");
}
let dashboardBusy = false, dashboardPending = false;
async function updateDashboard() {
    if (dashboardBusy) { dashboardPending = true; return; }
    if (document.hidden) return;
    dashboardBusy = true;
    const generation = dashboardGeneration;
    try {
        const requests = [];
        if (selectedDeviceId) requests.push(loadDeviceInfo());
        if (selectedShipmentId) requests.push(loadCurrentData(), loadStatistics(), loadTemperatureHistory(), loadShipmentInfo(), loadExcursionInfo());
        const results = await Promise.allSettled(requests);
        if (generation !== dashboardGeneration) return;
        const failed = results.filter(result => result.status === "rejected"), message = $("dashboard-message");
        message.classList.toggle("error", failed.length > 0);
        message.textContent = failed.length ? "일부 요약 정보를 불러오지 못했습니다. " + failed[0].reason.message : "요약·상세 정보는 5초마다 갱신됩니다. 목록은 조회 버튼으로 갱신합니다.";
        if (!tempChart) message.textContent += " 그래프를 불러오지 못했습니다. 목록 조회는 가능합니다.";
    } finally {
        dashboardBusy = false;
        if (dashboardPending) { dashboardPending = false; updateDashboard(); }
    }
}
// DB 값을 HTML로 해석하지 않고 텍스트로 표시합니다.
function emptyRow(body, columns, text) {
    const row = document.createElement("tr"), cell = document.createElement("td");
    cell.colSpan = columns; cell.textContent = text; row.append(cell); body.replaceChildren(row);
}
function viewRecords(field, value) {
    const form = $("sensor-query");
    for (const control of form.elements) if (control.name) control.value = control.name === "page_size" ? "50" : "";
    form.elements.namedItem(field).value = value;
    form.requestSubmit(); location.hash = "sensor-records";
}
function rowActions(item, kind) {
    const group = document.createElement("div"), key = kind === "device" ? "device_id" : "shipment_id";
    group.className = "row-actions";
    for (const action of ["상세", "측정 기록"]) {
        const button = document.createElement("button");
        button.type = "button"; button.className = "secondary"; button.textContent = action;
        button.setAttribute("aria-label", (kind === "shipment" ? item.tracking_number || item[key] : item[key]) + " " + action + " 보기");
        button.addEventListener("click", () => {
            if (action === "측정 기록") { viewRecords(key, item[key]); return; }
            if (kind === "device") { selectedDeviceId = item.device_id; $("device-detail-panel").hidden = false; renderDevice(item); }
            else { selectShipment(item.shipment_id); renderShipment(item); }
            const heading = $(kind + "-detail-title");
            heading.tabIndex = -1; heading.focus({ preventScroll: true }); heading.scrollIntoView({ block: "start" });
        });
        group.append(button);
    }
    return group;
}
function loggerRaw(value) { return value == null ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value); }
function showLogger(item) {
    const payload = item.latest_payload;
    const values = [["로거 ID", item.node_id], ["허브 ID", item.hub_id], ["장치 ID",item.device_id],
        ["최초 서버 수신 (KST)",backupTime(item.first_received_at)], ["마지막 서버 수신 (KST)",backupTime(item.last_received_at)],
        ["마지막 일반 수신 (KST)",backupTime(item.last_unretained_at)], ["수신 횟수",item.receipt_count],
        ["마지막 메시지 구분",item.latest_retained ? "보존 status 재전달" : "일반 status 수신"], ["통신 상태","미판정"],
        ...["schema","fw_ver","hw_rev","generation","next_seq","unsent","batt_mv","flags","rtc_epoch","seen_at","matching"].map(key => [key + " (허브 원본)",loggerRaw(payload[key])])];
    const fragment = document.createDocumentFragment();
    for (const [key,value] of values) {
        const term = document.createElement("dt"), description = document.createElement("dd");
        term.textContent = key; description.textContent = loggerRaw(value); fragment.append(term,description);
    }
    $("logger-detail-fields").replaceChildren(fragment);
    $("logger-raw-json").textContent = JSON.stringify(payload,null,2);
    setText("logger-detail-title","로거 상태 상세 · " + item.hub_id + " / " + item.node_id);
    $("logger-detail").hidden = false;
    $("logger-detail-title").focus({preventScroll:true}); $("logger-detail").scrollIntoView({block:"start"});
}
function loggerActions(item) {
    const group = document.createElement("div"); group.className = "row-actions";
    for (const [label,action] of [["상태 상세",()=>showLogger(item)],["측정 기록",()=>viewRecords("device_id",item.device_id)]]) {
        const button = document.createElement("button"); button.type="button"; button.className="secondary";
        button.textContent=label; button.setAttribute("aria-label",item.device_id+" "+label);
        button.addEventListener("click",action); group.append(button);
    }
    return group;
}
function sequenceRange(item) {
    if (item.seq_from == null || item.seq_to == null) return "—";
    return item.seq_from === item.seq_to ? String(item.seq_from) : item.seq_from + " ~ " + item.seq_to;
}
function dateRange(first, last) {
    if (!first || first === last) return dateTime(last || first);
    return dateTime(first) + " ~ " + dateTime(last);
}
function measurementTemperature(value) {
    return value == null || !Number.isFinite(Number(value)) ? "—" : Number(value).toFixed(2) + " ℃";
}
function sensorPointsButton(item) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary";
    button.textContent = "측정값 보기";
    button.setAttribute("aria-label", display(item.tracking_number || item.shipment_id || item.device_id) + " 측정값 보기");
    button.addEventListener("click", () => {
        const {start_date, end_date, state} = viewers.sensor.filters;
        const query = {device_id: item.device_id, page_size: "50"};
        if (item.shipment_id == null) query.unassigned = "true";
        else query.shipment_id = item.shipment_id;
        if (start_date) query.start_date = start_date;
        if (end_date) query.end_date = end_date;
        if (state) query.state = state;
        viewers["sensor-points"].filters = query;
        setText("sensor-points-title", "개별 측정값 · " + display(item.tracking_number || item.shipment_id || item.device_id));
        $("sensor-points-panel").hidden = false;
        loadViewer("sensor-points");
        $("sensor-points-title").focus({preventScroll: true});
        $("sensor-points-panel").scrollIntoView({block: "start"});
    });
    return button;
}
function closeSensorPoints() {
    const detail = viewers["sensor-points"];
    detail.controller?.abort();
    detail.controller = null;
    $("sensor-points-panel").hidden = true;
}
function receiveMatchLabel(value) {
    const labels = {MATCHED: "연결 완료", MISSING_INVOICE: "송장 없음", UNKNOWN_INVOICE: "등록 전 송장",
        AMBIGUOUS_INVOICE: "송장 확인 필요", INVOICE_CONFLICT: "송장 충돌"};
    return labels[value] || value;
}
const viewers = {
    logger: { endpoint: "/api/logger-nodes", columns: [
        i=>i.node_id, i=>i.hub_id, i=>loggerRaw(i.latest_payload.matching?.invoice_no),
        i=>loggerRaw(i.latest_payload.batt_mv), i=>backupTime(i.last_received_at), i=>loggerActions(i)] },
    device: { endpoint: "/api/devices", columns: [i => i.device_id, i => i.serial_number, i => i.firmware_version, i => i.battery, i => dateTime(i.last_seen), i => statusLabel(i.status), i => rowActions(i, "device")] },
    shipment: { endpoint: "/api/shipments", columns: [i => i.tracking_number || i.shipment_id, i => i.product_name, i => i.origin, i => i.destination, i => statusLabel(i.status), i => rowActions(i, "shipment")] },
    sensor: { endpoint: "/api/sensor-data/groups", columns: [
        i => i.tracking_number || i.shipment_id || "미연결", i => i.product_name, i => i.device_id,
        i => dateRange(i.measured_from, i.measured_to), i => sequenceRange(i),
        i => i.record_count.toLocaleString("ko-KR") + "건",
        i => i.min_temp == null ? "—" : measurementTemperature(i.min_temp) + " ~ " + measurementTemperature(i.max_temp),
        sensorPointsButton
    ] },
    "sensor-points": { endpoint: "/api/sensor-data", columns: [
        i => i.sequence_no, i => i.data_id, i => dateTime(i.measured_at),
        i => dateTime(i.received_at), i => measurementTemperature(i.temperature), i => statusLabel(i.state)
    ] },
    "ingest-groups": { endpoint: "/api/ingest-groups", columns: [
        i => i.invoice_no || i.shipment_id || "미연결", i => i.product_name,
        i => i.hub_id + " / " + i.node_id, i => sequenceRange(i),
        i => i.record_count.toLocaleString("ko-KR") + "건",
        i => i.batch_count + "개", i => i.retry_count + "회",
        i => backupTime(i.last_received_at), i => receiveMatchLabel(i.match_status)
    ] }
};
function selectShipment(id) {
    selectedShipmentId = id.trim();
    $("shipment-detail-panel").hidden = false;
    $("overview-readings").hidden = false;
    if (assignmentShipment !== selectedShipmentId) resetAssignmentSelection(selectedShipmentId);
    resetArrival(selectedShipmentId);
    dashboardGeneration += 1;
    $("overview-shipment").value = selectedShipmentId;
    setText("overview-selection", "선택한 배송을 불러오는 중입니다.");
    for (const id of ["current-temp","max-temp","min-temp","avg-temp","excursion-count","excursion-time","current-excursion-time","chart-allowed-temp"]) setText(id, "—");
    setStatus("temperature-state", "NO_DATA");
    setText("latest-reading-info", "데이터를 불러오는 중입니다.");
    renderShipment({shipment_id:selectedShipmentId});
    loadCertificateHistory(1);
    if (tempChart) { tempChart.data.labels = []; tempChart.data.datasets[0].data = []; tempChart.update("none"); }
    $("dashboard-message").classList.remove("error");
    setText("dashboard-message", "선택한 배송을 불러오는 중입니다.");
    updateDashboard();
}
$("overview-query").addEventListener("submit", event => {
    event.preventDefault();
    const id = $("overview-shipment").value.trim();
    if (id) selectShipment(id);
});
function pageButtons(name, busy) {
    const viewer = viewers[name];
    $(name + "-prev").disabled = busy || !viewer.valid || viewer.page <= 1;
    $(name + "-next").disabled = busy || !viewer.valid || !viewer.hasNext;
}
function renderRows(name, items) {
    const viewer = viewers[name], body = $(name + "-table-body");
    if (!items.length) { emptyRow(body, viewer.columns.length, name === "logger" ? "조회된 로거가 없습니다. 첫 등록은 ingest 실행과 허브 status 전송이 필요합니다." : "조회 조건에 맞는 데이터가 없습니다."); return; }
    const fragment = document.createDocumentFragment();
    for (const item of items) {
        const row = document.createElement("tr");
        for (const column of viewer.columns) {
            const cell = document.createElement("td"), value = column(item);
            if (value instanceof Node) cell.append(value); else cell.textContent = display(value);
            row.append(cell);
        }
        fragment.append(row);
    }
    body.replaceChildren(fragment);
}
async function loadViewer(name, page = 1) {
    if (name === "sensor") closeSensorPoints();
    const viewer = viewers[name]; viewer.controller?.abort();
    const controller = new AbortController(); viewer.controller = controller;
    const message = $(name + "-message"), body = $(name + "-table-body");
    message.classList.remove("error"); message.textContent = "조회 중입니다…";
    body.setAttribute("aria-busy", "true"); pageButtons(name, true);
    emptyRow(body, viewer.columns.length, "데이터를 불러오는 중입니다.");
    setText(name + "-page-info", "조회 중");
    const query = new URLSearchParams(viewer.filters); query.set("page", page);
    try {
        const data = await fetchJSON(viewer.endpoint + "?" + query, controller.signal);
        if (viewer.controller !== controller) return;
        if (!Array.isArray(data.items)) throw new Error("목록 응답을 확인해주세요.");
        if (data.total_pages > 0 && page > data.total_pages) { await loadViewer(name, data.total_pages); return; }
        viewer.page = data.page; viewer.hasNext = data.has_next; viewer.valid = true;
        renderRows(name, data.items);
        if (name === "logger" && viewer.total !== data.total) {
            viewer.total = data.total;
            if (viewers.device.valid) loadViewer("device",viewers.device.page);
        }
        if (name === "shipment") {
            const suggestions = $("overview-shipments");
            suggestions.replaceChildren(...data.items.map(item => {
                const option = document.createElement("option");
                option.value = item.shipment_id; option.label = display(item.tracking_number) + " · " + display(item.product_name); return option;
            }));
        }
        const start = data.items.length ? (data.page - 1) * data.page_size + 1 : 0, end = start ? start + data.items.length - 1 : 0;
        setText(name + "-page-info", "총 " + data.total.toLocaleString("ko-KR") + "개 · " + start + "–" + end + "개 표시 · " + (data.total_pages ? data.page : 0) + " / " + data.total_pages + "페이지");
        message.textContent = "조회 완료 · " + new Date().toLocaleTimeString("ko-KR");
    } catch (error) {
        if (viewer.controller !== controller) return;
        viewer.valid = false; message.classList.add("error");
        message.textContent = error.message + " 조회 버튼을 눌러 다시 시도할 수 있습니다.";
        emptyRow(body, viewer.columns.length, "데이터를 불러오지 못했습니다."); setText(name + "-page-info", "조회 실패");
    } finally {
        if (viewer.controller === controller) { body.setAttribute("aria-busy", "false"); pageButtons(name, false); }
    }
}
for (const name of Object.keys(viewers)) {
    const viewer = viewers[name], form = $(name + "-query");
    viewer.page = 1;
    viewer.filters = {page_size: name === "ingest-groups" ? "10" : "50"};
    viewer.valid = false;
    $(name + "-prev").addEventListener("click", () => loadViewer(name, viewer.page - 1));
    $(name + "-next").addEventListener("click", () => loadViewer(name, viewer.page + 1));
    if (!form) continue;
    form.addEventListener("submit", event => {
        event.preventDefault();
        const filters = Object.fromEntries([...new FormData(form)].map(([key, value]) => [key, value.trim()]).filter(([, value]) => value));
        if (name === "sensor" && filters.start_date && filters.end_date && filters.start_date > filters.end_date) {
            closeSensorPoints();
            viewer.controller?.abort(); viewer.controller = null; viewer.valid = false;
            $("sensor-table-body").setAttribute("aria-busy", "false");
            emptyRow($("sensor-table-body"), viewer.columns.length, "조회 날짜를 확인해주세요.");
            setText("sensor-page-info", "조회 조건 확인"); pageButtons(name, false);
            const message = $("sensor-message"); message.classList.add("error");
            message.textContent = "시작일은 종료일보다 늦을 수 없습니다. 날짜를 확인해주세요."; return;
        }
        viewer.filters = filters; loadViewer(name, 1);
    });
    // 입력값 초기화가 완료된 다음 다시 조회합니다.
    form.addEventListener("reset", () => setTimeout(() => form.requestSubmit(), 0));
    form.elements.namedItem("page_size").addEventListener("change", () => form.requestSubmit());
    loadViewer(name);
}
$("sensor-points-close").addEventListener("click", closeSensorPoints);
$("logger-refresh").addEventListener("click",()=>loadViewer("logger",viewers.logger.page));
setInterval(()=>{if(!document.hidden && viewers.logger.valid)loadViewer("logger",viewers.logger.page);},15000);
updateDashboard();
setInterval(updateDashboard, 5000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) updateDashboard(); });

// 백업·복원 기록은 DB 조회와 독립적으로 읽습니다.
const backupLabels = {pending:"미실행",running:"진행 중으로 기록됨",success:"백업 성공",failed:"백업 실패"};
const restoreLabels = {pending:"미실행",running:"진행 중으로 기록됨",passed:"복원 검증 통과",failed:"복원 검증 실패"};
const cleanupLabels = {not_created:"미생성",pending:"정리 대기",removed:"정리 완료",failed:"정리 실패",unknown:"확인 필요"};
const backupDetailIds = ["backup-run-id","backup-created","backup-completed","backup-size","backup-file","backup-own-verification","restore-run-id","restore-started","restore-completed","restore-cleanup","restore-updated"];
function backupTime(value) {
    if (!value) return "—";
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? "시각 확인 필요" : new Intl.DateTimeFormat("ko-KR", {timeZone:"Asia/Seoul",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false}).format(parsed);
}
function backupState(id, label, state) {
    setText(id, label);
    $(id).classList.remove("ok","problem","waiting");
    $(id).classList.add(state === "success" || state === "passed" ? "ok" : state === "failed" || state === "unavailable" ? "problem" : "waiting");
}
function resetBackupPanel(label) {
    backupDetailIds.forEach(id => setText(id, "—"));
    setText("backup-notice", "");
    emptyRow($("backup-counts"), 2, label);
}
function backupRows(id, rows, empty) {
    if (!rows.length) { emptyRow($(id), 2, empty); return; }
    const fragment = document.createDocumentFragment();
    for (const values of rows) {
        const row = document.createElement("tr");
        for (const value of values) { const cell = document.createElement("td"); cell.textContent = String(value); row.append(cell); }
        fragment.append(row);
    }
    $(id).replaceChildren(fragment);
}
function renderBackupStatus(data) {
    resetBackupPanel("검증 기록이 없습니다.");
    const backup = data.latest_backup, restore = data.last_verification;
    const notes = [];
    if (data.source) {
        notes.push('백업 실행 위치 · '+data.source.executor+' / 대상 · AWS RDS');
        notes.push('결과 전달 · '+backupTime(data.received_at)+' / PC 확인 · '+backupTime(data.source_checked_at));
        if (data.stale) notes.push('갱신 지연 · PC 실행 상태와 AWS 관리 연결을 확인하세요.');
    }
    backupState("backup-state", backup ? backupLabels[backup.backup_status] || "확인 필요" : data.history_complete ? "백업 기록 없음" : "기록 확인 필요", backup?.backup_status);
    backupState("restore-state", restore ? restoreLabels[restore.verification_status] || "확인 필요" : data.history_complete ? "복원 검증 기록 없음" : "기록 확인 필요", restore?.verification_status);
    if (backup) {
        setText("backup-run-id", backup.id);
        setText("backup-created", backupTime(backup.created_at));
        setText("backup-completed", backupTime(backup.backup_completed_at));
        setText("backup-size", backup.archive_bytes == null ? "—" : (backup.archive_bytes / 1024).toFixed(1) + " KB");
        setText("backup-file", backup.archive_available ? (data.source ? "담당자 PC에 파일 있음 · 마지막 전달 기준" : "이 PC에 파일 있음 (현재 체크섬 재검사 아님)") : "파일 없음 / 확인 필요");
        setText("backup-own-verification", restoreLabels[backup.verification_status] || "확인 필요");
        if (backup.backup_status === "success" && !backup.archive_available) notes.push("백업 성공 기록은 있지만 현재 백업 파일을 찾을 수 없습니다.");
        notes.push(backup.offsite_copy === "not_configured" ? "다른 장비로의 백업 보관은 아직 설정하지 않았습니다." : "다른 장비의 보관 상태는 별도 확인이 필요합니다.");
    }
    if (restore) {
        setText("restore-run-id", restore.id);
        setText("restore-started", backupTime(restore.verification_started_at));
        setText("restore-completed", restore.verification_status === "passed" ? backupTime(restore.verification_completed_at) : "완료 확인 안 됨");
        setText("restore-updated", backupTime(restore.updated_at));
        setText("restore-cleanup", cleanupLabels[restore.cleanup_status] || "확인 필요");
        backupRows("backup-counts", Object.entries(restore.table_counts).map(([name,count])=>[name, count.toLocaleString("ko-KR") + "개"]), "테이블 기록이 없습니다.");
        if (backup && backup.id !== restore.id) notes.push("최근 백업과 마지막 복원 확인의 대상이 다릅니다. 각 백업 ID를 확인해주세요.");
        if (restore.cleanup_status === "failed") notes.push("검증용 DB 정리에 실패했습니다. 실행 결과를 확인해주세요.");
    }
    if (backup?.backup_status === "running" || restore?.verification_status === "running") notes.push("진행 상태는 저장된 기록입니다. 작업이 중단되어도 남을 수 있으므로 마지막 기록 시각을 확인해주세요.");
    if (backup?.tool_warning || restore?.tool_warning) notes.push("백업·복원 도구의 경고가 기록되어 추가 확인이 필요합니다.");
    setText("backup-notice", notes.join(" "));
    $("backup-message").classList.toggle("error", !data.history_complete || data.stale);
    if (data.stale) {
        $("backup-state").classList.remove("ok");
        $("backup-state").classList.add("waiting");
        $("restore-state").classList.remove("ok");
        $("restore-state").classList.add("waiting");
    }
    setText("backup-message", data.stale ? "결과 갱신 지연 · 마지막으로 전달된 결과입니다." : data.history_complete ? "상태 확인: " + backupTime(data.checked_at) + " (KST)" : "일부 기록을 읽지 못했습니다. 아래 결과는 읽을 수 있는 기록 기준이며 최신 결과인지 확인이 필요합니다.");
}
let backupStatusBusy = false;
async function loadBackupStatus() {
    if (backupStatusBusy) return;
    backupStatusBusy = true;
    $("backup-refresh").disabled = true;
    $("backup-status").setAttribute("aria-busy", "true");
    try { renderBackupStatus(await fetchJSON("/api/backup-status")); }
    catch (error) {
        resetBackupPanel("조회 실패");
        backupState("backup-state", "조회 실패", "unavailable");
        backupState("restore-state", "조회 실패", "unavailable");
        $("backup-message").classList.add("error");
        setText("backup-message", error.message + " 상태 새로고침을 눌러 다시 확인해주세요.");
    } finally {
        backupStatusBusy = false;
        $("backup-refresh").disabled = false;
        $("backup-status").setAttribute("aria-busy", "false");
    }
}
$("backup-refresh").addEventListener("click", loadBackupStatus);
loadBackupStatus();
setInterval(() => { if (!document.hidden) loadBackupStatus(); }, 10 * 60 * 1000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) loadBackupStatus(); });


// Saved certificates are separate from the live shipment data.
let certificateHistoryGeneration = 0, certificateHistoryPage = 1, certificateHistoryShipment = '';
let certificateHistoryLoading = false;
async function loadCertificateHistory(page = 1) {
    const generation = ++certificateHistoryGeneration, shipment = selectedShipmentId;
    certificateHistoryShipment = shipment;
    certificateHistoryLoading = true;
    const body = $('certificate-history-body'), message = $('certificate-history-message');
    $('certificate-prev').disabled = $('certificate-next').disabled = true;
    emptyRow(body, 4, '발행 이력을 불러오는 중입니다.');
    message.textContent = '발행 이력 조회 중'; message.classList.remove('error');
    try {
        const data = await fetchJSON('/api/certificates?shipment_id=' + encodeURIComponent(shipment) + '&page=' + page);
        if (generation !== certificateHistoryGeneration || shipment !== selectedShipmentId) return;
        if (!data.items.length) emptyRow(body, 4, '아직 발행한 증명서가 없습니다. 미리보기에서 발행하여 저장을 눌러주세요.');
        else {
            const rows = data.items.map(item => {
                const row = document.createElement('tr');
                for (const value of [item.document_number, backupTime(item.captured_at), backupTime(item.issued_at)]) {
                    const cell = document.createElement('td'); cell.textContent = value; row.append(cell);
                }
                const cell = document.createElement('td'), link = document.createElement('a');
                link.href = API_BASE + '/dashboard/certificates/' + encodeURIComponent(item.id);
                link.target = '_blank'; link.rel = 'noopener'; link.textContent = '저장본 열기 · 재출력';
                link.setAttribute('aria-label', item.document_number + ' 저장본 열기 · 재출력');
                cell.append(link); row.append(cell); return row;
            });
            body.replaceChildren(...rows);
        }
        certificateHistoryPage = page;
        message.textContent = '발행 ' + data.total + '건 · ' + page + '페이지 · 시각 KST';
        $('certificate-prev').disabled = page <= 1;
        $('certificate-next').disabled = !data.has_next;
    } catch (error) {
        if (generation !== certificateHistoryGeneration) return;
        emptyRow(body,4,'발행 이력을 확인하지 못했습니다.');
        message.textContent = error.message; message.classList.add('error');
    } finally { if (generation === certificateHistoryGeneration) certificateHistoryLoading = false; }
}
$('certificate-refresh').addEventListener('click', () => loadCertificateHistory(1));
$('certificate-prev').addEventListener('click', () => loadCertificateHistory(certificateHistoryPage - 1));
$('certificate-next').addEventListener('click', () => loadCertificateHistory(certificateHistoryPage + 1));
window.addEventListener('focus', () => { if (selectedShipmentId && !certificateHistoryLoading) loadCertificateHistory(1); });


let operationsBusy = false;
async function loadOperations() {
    if (operationsBusy) return;
    operationsBusy = true;
    try {
        const data = await fetchJSON('/api/operations');
        for (const key of ['devices','shipments','records']) setText('ops-'+key, data[key].toLocaleString('ko-KR')+'개');
        setText('ops-last', data.last_received ? dateTime(data.last_received) : '수신 기록 없음');
        setText('ops-attention', '확인 필요: 허용 온도 미등록·오류 배송 '+data.limits_missing+'개 · 배송 기간 밖 측정 기록 '+data.outside_period+'개');
        $('ops-message').classList.remove('error');
        setText('ops-message','DB 조회 성공 · '+new Date().toLocaleTimeString('ko-KR'));
    } catch (error) {
        for (const id of ['ops-devices','ops-shipments','ops-records','ops-last']) setText(id,'확인 불가');
        setText('ops-attention',''); $('ops-message').classList.add('error');
        setText('ops-message',error.message);
    } finally {operationsBusy=false;}
}
loadOperations();
setInterval(()=>{if(!document.hidden) loadOperations();},15000);


const ingestProjectionLabels = { PROJECTED:"배송 조회에 반영", UNMATCHED_INVOICE:"송장 미매칭", NO_MEASUREMENT_TIME:"측정 시각 미확정", PROJECTION_CONFLICT:"기존 기록과 충돌" };
let ingestPage = 1, ingestBatchPage = 1, ingestBusy = false;
async function loadIngestStatus(page = ingestPage, batchPage = ingestBatchPage) {
    if (ingestBusy) return;
    ingestBusy = true;
    for (const id of ['ingest-refresh','ingest-prev','ingest-next','ingest-batch-prev','ingest-batch-next']) $(id).disabled = true;
    const notice = $('ingest-duplicate-notice');
    try {
        const data = await fetchJSON('/api/ingest-status?page=' + page + '&batch_page=' + batchPage);
        for (const key of ['records','projected','unmatched','untimed']) setText('ingest-' + key, data.summary[key].toLocaleString('ko-KR') + '개');
        setText('ingest-duplicates',data.summary.duplicate_records.toLocaleString('ko-KR') + '건');
        setText('ingest-retries',data.summary.batch_retries.toLocaleString('ko-KR') + '회');
        notice.classList.remove('has-duplicates','unavailable');
        if (data.summary.batch_retries > 0) {
            notice.classList.add('has-duplicates');
            notice.textContent = '중복 처리됨 · 배치 재수신 ' + data.summary.batch_retries.toLocaleString('ko-KR') + '회에서 원본 ' + data.summary.duplicate_records.toLocaleString('ko-KR') + '건을 추가 저장하지 않았습니다. 저장된 원본은 ' + data.summary.records.toLocaleString('ko-KR') + '건입니다. 마지막 재수신 ' + backupTime(data.summary.last_duplicate_received);
        } else {
            notice.textContent = '아직 재수신된 배치가 없습니다. 저장된 원본은 ' + data.summary.records.toLocaleString('ko-KR') + '건입니다.';
        }
        const batchRows = data.batches.map(item => {
            const row = document.createElement('tr');
            const values = [backupTime(item.last_received_at),item.hub_id + ' / 로거 ID ' + item.node_id,
                item.batch_id + ' / seq ' + item.seq_from + '~' + item.seq_to,
                item.record_count.toLocaleString('ko-KR') + '건',item.receipt_count.toLocaleString('ko-KR') + '회',
                item.retry_count.toLocaleString('ko-KR') + '회',item.duplicate_records.toLocaleString('ko-KR') + '건'];
            for (const value of values) { const cell = document.createElement('td'); cell.textContent = value; row.append(cell); }
            const cell = document.createElement('td'), badge = document.createElement('span');
            badge.className = 'ingest-badge' + (item.retry_count > 0 ? ' duplicate' : '');
            badge.textContent = item.retry_count > 0 ? '중복 처리됨' : '최초 수신';
            cell.append(badge); row.append(cell); return row;
        });
        if (batchRows.length) $('ingest-batch-body').replaceChildren(...batchRows);
        else emptyRow($('ingest-batch-body'),8,'아직 수신된 배치가 없습니다.');
        ingestBatchPage = batchPage;
        setText('ingest-batch-page-info',batchPage + '페이지 · 전체 배치 ' + data.summary.batches + '개');
        $('ingest-batch-prev').disabled = batchPage <= 1; $('ingest-batch-next').disabled = !data.batch_has_next;
        const rows = data.items.map(item => {
            const row = document.createElement('tr');
            const note = item.match_status === 'INVOICE_CONFLICT' ? '송장 충돌 확인 필요' : ingestProjectionLabels[item.projection_status] || item.projection_status;
            const values = [backupTime(item.received_at), item.hub_id + ' / ' + item.device_id,
                item.batch_id + ' / ' + item.sequence_no, item.invoice_no || item.shipment_id || '미매칭',
                item.time_synced ? dateTime(item.measured_at) : '시각 미확정', temperature(item.temperature),
                item.flags_hex + ' (' + item.flags + ')', note];
            for (const value of values) { const cell = document.createElement('td'); cell.textContent = value; row.append(cell); }
            return row;
        });
        if (rows.length) $('ingest-body').replaceChildren(...rows);
        else emptyRow($('ingest-body'),8,'새 수신 방식으로 저장된 기록이 없습니다.');
        ingestPage = page;
        setText('ingest-page-info',page + '페이지 · 원본 ' + data.summary.records + '개');
        setText('ingest-message','배치 ' + data.summary.batches + '개 · 충돌 확인 필요 ' + data.summary.conflicts + '개 · 마지막 수신 ' + backupTime(data.summary.last_received) + ' · 확인 ' + backupTime(data.checked_at));
        $('ingest-message').classList.remove('error');
        $('ingest-prev').disabled = page <= 1; $('ingest-next').disabled = !data.has_next;
    } catch (error) {
        for (const key of ['records','projected','unmatched','untimed']) setText('ingest-' + key,'확인 불가');
        setText('ingest-duplicates','확인 불가'); setText('ingest-retries','확인 불가');
        notice.textContent = '중복 처리 결과를 확인하지 못했습니다. 수신 기록 새로고침을 눌러 다시 확인하세요.';
        notice.classList.remove('has-duplicates'); notice.classList.add('unavailable');
        emptyRow($('ingest-body'),8,'허브 수신 기록을 조회하지 못했습니다.');
        emptyRow($('ingest-batch-body'),8,'배치별 중복 처리 결과를 조회하지 못했습니다.');
        setText('ingest-page-info',''); setText('ingest-batch-page-info','');
        setText('ingest-message',error.message); $('ingest-message').classList.add('error');
    } finally { ingestBusy=false; $('ingest-refresh').disabled=false; }
}
function refreshIngest() {
    loadIngestStatus();
    if (!viewers["ingest-groups"].controller || !$("ingest-status").hidden) {
        loadViewer("ingest-groups", viewers["ingest-groups"].page);
    }
}
$('ingest-refresh').addEventListener('click', refreshIngest);
$('ingest-prev').addEventListener('click',()=>loadIngestStatus(ingestPage-1));
$('ingest-next').addEventListener('click',()=>loadIngestStatus(ingestPage+1));
$('ingest-batch-prev').addEventListener('click',()=>loadIngestStatus(ingestPage,ingestBatchPage-1));
$('ingest-batch-next').addEventListener('click',()=>loadIngestStatus(ingestPage,ingestBatchPage+1));
refreshIngest();
setInterval(()=>{if(!document.hidden)refreshIngest();},15000);

// Keep a retry tied to the same request, including after a lost response or tab refresh.
const shipmentCreateForm = $("shipment-create-form"), shipmentCreateFields = $("shipment-create-fields");
const shipmentCreateSubmit = $("shipment-create-submit"), shipmentCreateNext = $("shipment-create-next");
const shipmentDraftKey = "coldchain.shipment-create.v1";
let shipmentAttempt = null, shipmentSaved = null, shipmentCreating = false;
function storeShipmentAttempt() {
    try {
        if (shipmentAttempt) sessionStorage.setItem(shipmentDraftKey, JSON.stringify({payload:shipmentAttempt,saved:shipmentSaved}));
        else sessionStorage.removeItem(shipmentDraftKey);
    } catch (_) { /* The current tab still keeps the request when browser storage is unavailable. */ }
}
function shipmentCreateMessage(message, error = false) {
    $("shipment-create-message").textContent = message;
    $("shipment-create-message").classList.toggle("error",error);
}
function showCreatedShipment(result) {
    shipmentSaved=result; storeShipmentAttempt();
    $("shipment-create-result").hidden=false;
    $("shipment-created-number").value=result.invoice_no;
    $("shipment-created-state").textContent="저장 확인 당시 상태: "+statusLabel(result.shipment.status);
    shipmentCreateFields.disabled=true; shipmentCreateSubmit.disabled=true;
    shipmentCreateSubmit.textContent="저장 완료"; shipmentCreateNext.hidden=false;
    shipmentCreateMessage("송장이 저장됐습니다. 번호를 선택해 복사하거나 아래에서 배송 정보를 확인하세요.");
}
function openCreatedShipment() {
    if (!shipmentSaved) return;
    const id=shipmentSaved.shipment.shipment_id, form=$("shipment-query");
    form.elements.namedItem("q").value=id;form.elements.namedItem("status").value="";
    viewers.shipment.filters={q:id,page_size:form.elements.namedItem("page_size").value};
    loadViewer("shipment",1);selectShipment(id);loadOperations();
    const heading=$("shipment-detail-title");heading.tabIndex=-1;heading.focus({preventScroll:true});heading.scrollIntoView({block:"start"});
}
$("shipment-created-open").addEventListener("click",openCreatedShipment);
$("shipment-created-number").addEventListener("click",event=>event.currentTarget.select());
shipmentCreateNext.addEventListener("click",()=>{
    if (shipmentCreating) return;
    shipmentAttempt=null;shipmentSaved=null;storeShipmentAttempt();
    shipmentCreateFields.disabled=false;shipmentCreateForm.reset();
    shipmentCreateSubmit.disabled=false;shipmentCreateSubmit.textContent="송장 생성";
    shipmentCreateNext.hidden=true;$("shipment-create-result").hidden=true;
    shipmentCreateMessage("");shipmentCreateForm.elements.namedItem("product_name").focus();
});
shipmentCreateForm.addEventListener("submit",async event=>{
    event.preventDefault();if (shipmentCreating || shipmentSaved) return;
    if (!shipmentAttempt) {
        if (!shipmentCreateForm.reportValidity()) return;
        const fields=Object.fromEntries(new FormData(shipmentCreateForm));
        for (const key of ["product_name","origin","destination"]) fields[key]=String(fields[key]).trim();
        if (["product_name","origin","destination"].some(key=>!fields[key])) { shipmentCreateMessage("제품명·출발지·도착지를 입력해주세요.",true);return; }
        const low=Number(fields.min_temp),high=Number(fields.max_temp);
        if (!Number.isFinite(low)||!Number.isFinite(high)||low>=high) { shipmentCreateMessage("최저·최고 허용 온도를 확인해주세요.",true);return; }
        if (!globalThis.crypto?.randomUUID) { shipmentCreateMessage("FastAPI Dashboard 주소로 접속해 다시 시도해주세요.",true);return; }
        const interval=Number(fields.interval_s);
        if (!Number.isInteger(interval)||interval<1||interval>65535) { shipmentCreateMessage('측정 주기는 1~65535초 정수로 입력해주세요.',true);return; }
        shipmentAttempt={request_id:crypto.randomUUID(),...fields,min_temp:low,max_temp:high,interval_s:interval};storeShipmentAttempt();
    }
    shipmentCreating=true;shipmentCreateFields.disabled=true;shipmentCreateSubmit.disabled=true;
    shipmentCreateForm.setAttribute("aria-busy","true");shipmentCreateMessage("송장을 저장하고 있습니다…");
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
    try {
        const response=await fetch(API_BASE+"/api/shipments",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(shipmentAttempt),signal:controller.signal});
        const data=await response.json();
        if (!response.ok) {
            if (response.status===422||response.status===403) { shipmentAttempt=null;storeShipmentAttempt();shipmentCreateFields.disabled=false; }
            throw new Error(typeof data.detail==="string"?data.detail:"입력 내용을 확인해주세요.");
        }
        if (!data.shipment?.shipment_id||!data.invoice_no) throw new Error("저장 결과 형식을 확인하지 못했습니다.");
        showCreatedShipment(data);
        const query=$("shipment-query");query.elements.namedItem("q").value=data.invoice_no;query.elements.namedItem("status").value="";
        viewers.shipment.filters={q:data.invoice_no,page_size:query.elements.namedItem("page_size").value};
        loadViewer("shipment",1);selectShipment(data.shipment.shipment_id);loadOperations();
    } catch(error) {
        shipmentCreateMessage(shipmentAttempt?"저장 결과 확인이 필요합니다. 같은 요청으로 ‘저장 결과 확인’을 눌러주세요. "+(error.name==="AbortError"?"서버 응답이 늦어지고 있습니다.":error.message):error.message,true);
    } finally {
        clearTimeout(timer);shipmentCreating=false;shipmentCreateForm.removeAttribute("aria-busy");
        shipmentCreateSubmit.disabled=!!shipmentSaved;
        if (!shipmentSaved) shipmentCreateSubmit.textContent=shipmentAttempt?"저장 결과 확인":"송장 생성";
    }
});
try {
    const draft=JSON.parse(sessionStorage.getItem(shipmentDraftKey)||"null");
    if (draft?.payload && /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(draft.payload.request_id)) {
        shipmentAttempt=draft.payload;
        for (const key of ["product_name","origin","destination","min_temp","max_temp"]) shipmentCreateForm.elements.namedItem(key).value=shipmentAttempt[key]??"";
        $("shipment-create-panel").open=true;shipmentCreateFields.disabled=true;
        if (draft.saved?.shipment?.shipment_id && draft.saved?.invoice_no) showCreatedShipment(draft.saved);
        else {shipmentCreateSubmit.textContent="저장 결과 확인";shipmentCreateMessage("이전 저장 요청이 남아 있습니다. ‘저장 결과 확인’을 눌러 확인해주세요.");}
    }
} catch(_) { /* An invalid or unavailable tab draft never triggers a write automatically. */ }

const assignmentLabels={PENDING:"허브 응답 대기",APPLIED:"허브 배정 완료 · 출하 대기",FAILED:"허브 적용 실패",CONFLICT:"결과 확인 필요 · 자동 전송 중지"};
const assignmentReasons={invalid_request:"허브가 요청 형식을 거절했습니다.",unsupported_cmd:"허브에서 지원하지 않는 명령입니다.",unknown_node:"허브가 아직 해당 로거를 만나지 못했습니다.",assignment_open:"로거에 이미 열린 송장이 있습니다.",invoice_reused:"허브에서 이미 사용한 송장 번호입니다.",no_open_assignment:"허브에 열린 배정이 없습니다.",cancel_not_allowed:"출하 시작 이후에는 취소할 수 없습니다.",ambiguous_invoice:"허브에서 송장을 하나로 식별하지 못했습니다."};
let assignmentSnapshot=null,assignmentShipment='',assignmentStateGeneration=0,assignmentNodeGeneration=0;
let assignmentSending=false,assignmentOptions=[],assignmentPage=1,assignmentHasNext=false,assignmentDraft=null;
const assignmentStoreKey=id=>'coldchain.assignment.v1.'+id;

let releaseTarget = '', releasePreview = null, releaseBusy = false, releaseVersion = 0;
let releaseCompleted = false;
const releaseForm = $('assignment-release-form');
const releaseZero = releaseForm.elements.namedItem('zero_records');
const releaseSequence = releaseForm.elements.namedItem('final_seq');
const releaseEvidence = releaseForm.elements.namedItem('evidence');
const releaseConfirmation = releaseForm.elements.namedItem('confirmation');

function releaseMessage(text, error = false) {
    const message = $('assignment-release-message');
    message.textContent = text;
    message.classList.toggle('error', error);
}

function releaseControls() {
    const canConfirm = !!releasePreview;
    const useRange = releaseCompleted && !releaseZero.checked;
    releaseSequence.closest('label').hidden = !useRange;
    releaseEvidence.closest('label').hidden = !useRange;
    $('assignment-release-sequence-help').hidden = !useRange;
    releaseZero.disabled = releaseBusy;
    releaseSequence.disabled = releaseBusy || !useRange;
    releaseEvidence.disabled = releaseBusy || !useRange || releaseSequence.value === '';
    $('assignment-release-check').disabled = releaseBusy || (!releaseCompleted && !releaseZero.checked);
    $('assignment-release-confirm-line').hidden = !canConfirm;
    $('assignment-release-submit').hidden = !canConfirm;
    releaseConfirmation.disabled = releaseBusy || !canConfirm;
    $('assignment-release-submit').disabled = releaseBusy || !canConfirm;
}

function renderReleasePanel(data) {
    const command = data?.command, shipment = data?.shipment;
    const target = command ? shipment.shipment_id + ':' + command.cmd_id : '';
    if (releaseTarget !== target) {
        releaseTarget = target;
        releaseVersion++;
        releasePreview = null;
        releaseBusy = false;
        releaseForm.reset();
        releaseMessage('');
    }
    releaseCompleted = !!shipment && ['DELIVERED', 'COMPLETED'].includes(shipment.status);
    const activeDelivery = !!shipment && ['IN_TRANSIT', 'ARRIVED'].includes(shipment.status);
    const visible = !!(data?.release_enabled && command &&
        (command.closed_at || ((releaseCompleted || activeDelivery) && command.state === 'APPLIED')));
    $('assignment-release-panel').hidden = !visible;
    releaseForm.hidden = !visible || !!command?.closed_at;
    $('assignment-release-help').hidden = !!command?.closed_at;
    if (visible && command.closed_at) {
        releasePreview = null;
        releaseMessage('로거 배정이 해제됐습니다. ' + backupTime(command.closed_at));
    }
    releaseControls();
}

function releaseInputChanged() {
    if (releaseSequence.value === '') releaseEvidence.value = '';
    releasePreview = null;
    releaseConfirmation.value = '';
    releaseMessage('');
    releaseControls();
}

async function submitLoggerRelease(apply) {
    if (releaseBusy || releaseForm.hidden || (apply && !releasePreview)) return;
    const command = assignmentSnapshot?.command;
    const id = selectedShipmentId;
    if (!command || id !== assignmentShipment) return;
    if (!releaseCompleted && !releaseZero.checked) return;
    const payload = {cmd_id: command.cmd_id};
    if (releaseZero.checked) {
        payload.zero_records = true;
    } else if (releaseSequence.value !== '') {
        if (!releaseSequence.reportValidity()) return;
        if (!releaseEvidence.value) {
            releaseMessage('마지막 순번을 확인한 근거를 선택해 주세요.', true);
            releaseEvidence.focus();
            return;
        }
        payload.final_seq = releaseSequence.valueAsNumber;
        payload.evidence = releaseEvidence.value;
    }
    if (apply) payload.confirmation = releaseConfirmation.value.trim();
    else {
        releasePreview = null;
        releaseConfirmation.value = '';
    }
    const version = releaseVersion;
    releaseBusy = true;
    releaseControls();
    releaseMessage(apply ? '배정을 해제하고 있습니다…' : '저장된 측정 순번을 확인하고 있습니다…');
    const url = '/api/shipments/' + encodeURIComponent(id) + '/logger-release';
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 42000);
    try {
        const response = await fetch(API_BASE + url + (apply ? '' : '/check'), {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload), signal: controller.signal
        });
        const result = await response.json();
        if (version !== releaseVersion || id !== selectedShipmentId) return;
        if (!response.ok || (!result.eligible && !result.already_closed)) {
            releasePreview = null;
            releaseConfirmation.value = '';
            throw new Error(result.reasons?.join(' ') || result.detail || '해제 조건을 다시 확인해 주세요.');
        }
        if (result.released || result.already_closed) {
            releasePreview = null;
            releaseForm.hidden = true;
            releaseMessage('로거 배정이 해제됐습니다. 새 송장에 배정할 수 있습니다.');
            await loadShipmentAssignment();
            if (id === selectedShipmentId) loadAssignmentNodes(assignmentPage);
        } else {
            releasePreview = result;
            const checked = result.zero_records
                ? '출하 시작 순번과 허브의 다음 순번이 일치하며 저장 기록이 0건입니다.'
                : '확인 범위 ' + result.first_sequence + ' ~ ' + result.last_sequence + ' 저장 완료.';
            releaseMessage(checked + ' 송장 번호 ' + result.invoice + '을 입력하면 배정을 해제할 수 있습니다.');
        }
    } catch (error) {
        if (version === releaseVersion && id === selectedShipmentId) {
            releaseMessage(error.name === 'AbortError' ? '응답이 지연됩니다. 배정 상태를 새로고침해 주세요.' : error.message, true);
        }
    } finally {
        clearTimeout(timer);
        if (version === releaseVersion) {
            releaseBusy = false;
            releaseControls();
            if (!apply && releasePreview) releaseConfirmation.focus();
        }
    }
}

releaseSequence.addEventListener('input', releaseInputChanged);
releaseEvidence.addEventListener('change', releaseInputChanged);
releaseZero.addEventListener('change', releaseInputChanged);
$('assignment-release-check').addEventListener('click', () => submitLoggerRelease(false));
releaseForm.addEventListener('submit', event => {
    event.preventDefault();
    if (releasePreview) submitLoggerRelease(true);
});

function saveAssignmentDraft(){try{if(assignmentDraft)sessionStorage.setItem(assignmentStoreKey(assignmentShipment),JSON.stringify(assignmentDraft));else sessionStorage.removeItem(assignmentStoreKey(assignmentShipment));}catch(_){}}
function assignmentMessage(text,error=false){$('assignment-message').textContent=text;$('assignment-message').classList.toggle('error',error);}
function resetAssignmentSelection(id){
    renderReleasePanel(null);
    assignmentShipment=id;assignmentSnapshot=null;assignmentDraft=null;assignmentStateGeneration++;assignmentNodeGeneration++;
    try{const draft=JSON.parse(sessionStorage.getItem(assignmentStoreKey(id))||'null');if(draft?.request_id&&typeof draft.hub_id==='string'&&Number.isInteger(draft.node_id))assignmentDraft=draft;}catch(_){}
    $('assignment-config').textContent='';$('assignment-applied-config').textContent='';$('assignment-summary').replaceChildren();$('assignment-state').textContent='배정 상태 확인 중';
    $('assignment-invoice').textContent='선택 송장: '+id;assignmentMessage('');
    assignmentOptions = [];
    $('assignment-node').replaceChildren(new Option('로거 목록을 확인하고 있습니다.', ''));
    $('assignment-node').disabled = true;
    $('assignment-send-button').disabled = true;
    setText('assignment-node-note', '');
    setText('assignment-page-info', '');
    $('assignment-prev').disabled = $('assignment-next').disabled = true;
    $('assignment-logger-query').elements.namedItem('q').value='';assignmentPage=1;
    loadAssignmentNodes(1);
}
function selectedAssignmentNode(){try{return JSON.parse($('assignment-node').value);}catch(_){return null;}}
function renderAssignmentControl(){
    const command=assignmentSnapshot?.command,shipment=assignmentSnapshot?.shipment;
    const mayAssign=shipment?.status==='CREATED'&&(!command||command.state==='FAILED');
    for (const id of ['assignment-logger-query', 'assignment-send-form']) {
        $(id).hidden = !!shipment && !mayAssign;
    }
    const selected = selectedAssignmentNode();
    const canSend = selected && assignmentOptions.some(item =>
        item.available && item.hub_id === selected.hub_id && item.node_id === selected.node_id);
    $('assignment-node').disabled=assignmentSending||!mayAssign||!!assignmentDraft||!assignmentOptions.some(item=>item.available);
    $('assignment-send-button').disabled=assignmentSending||!mayAssign||(!assignmentDraft&&!canSend);
    $('assignment-send-button').textContent=assignmentSending?'전송 요청 저장 중…':assignmentDraft?'전송 결과 확인':command?.state==='FAILED'?'다시 지정하여 허브로 전송':'로거 지정 · 허브로 전송';
}
function describeAssignmentNode() {
    const selection = selectedAssignmentNode();
    const selected = selection && assignmentOptions.find(item =>
        item.hub_id === selection.hub_id && item.node_id === selection.node_id);
    const blocked = assignmentOptions.filter(item => !item.available);
    const lines = [];
    if (selected?.available) lines.push('선택한 로거 · ' + selected.hub_id + ' / ' + selected.node_id);
    if (blocked.length) {
        const list = blocked.map(item => {
            const state = item.assignment_state === 'CONFLICT' ? '설정 또는 응답 확인 필요' : '배정 중';
            return item.node_id + ' → 송장 ' + item.active_invoice_no + ' (' + state + ')';
        });
        lines.push(list.join(' · ') + '. 이전 배정을 해제한 뒤 배정·응답 새로고침을 누르세요.');
    }
    if (!assignmentOptions.length) lines.push('검색 조건에 맞는 등록 로거가 없습니다. 로거 ID와 허브의 상태 전송을 확인하세요.');
    $('assignment-node-note').textContent = lines.join(' ');
    renderAssignmentControl();
}
async function loadAssignmentNodes(page = assignmentPage, selectExactMatch = false) {
    const generation = ++assignmentNodeGeneration, shipment = assignmentShipment;
    const query = $('assignment-logger-query').elements.namedItem('q').value.trim();
    try {
        const data = await fetchJSON('/api/logger-assignment-options?' + new URLSearchParams({
            q: query, page: String(page), page_size: '20'
        }));
        if (generation !== assignmentNodeGeneration || shipment !== assignmentShipment) return;
        assignmentOptions = data.items;
        assignmentPage = data.page;
        assignmentHasNext = data.has_next;

        const select = $('assignment-node');
        const previous = select.value;
        const available = data.items.filter(item => item.available);
        const hint = data.items.length === 0 ? '조회된 등록 로거가 없습니다.' :
            available.length === 0 ? '선택 가능한 로거가 없습니다.' : '로거를 선택하세요';
        const options = [new Option(hint, '')];
        for (const item of data.items) {
            const label = item.hub_id + ' / 로거 ID ' + item.node_id +
                (item.available ? '' : ' · 송장 ' + item.active_invoice_no + ' 배정 중');
            const option = new Option(label, JSON.stringify({hub_id: item.hub_id, node_id: item.node_id}));
            option.disabled = !item.available;
            options.push(option);
        }
        if (options.length !== select.options.length ||
            options.some((option, i) => option.outerHTML !== select.options[i].outerHTML)) {
            select.replaceChildren(...options);
        }
        const exactMatch = available.filter(item => String(item.node_id) === query);
        if (assignmentDraft) {
            select.value = JSON.stringify({hub_id: assignmentDraft.hub_id, node_id: assignmentDraft.node_id});
        } else if (selectExactMatch && exactMatch.length === 1) {
            const {hub_id, node_id} = exactMatch[0];
            select.value = JSON.stringify({hub_id, node_id});
        } else {
            select.value = options.some(option => option.value === previous && !option.disabled) ? previous : '';
        }
        $('assignment-page-info').textContent = '등록 로거 ' + data.total + '개 · 현재 페이지 배정 가능 ' +
            available.length + '개 · ' + (data.total_pages ? data.page : 0) + ' / ' + data.total_pages + '페이지';
        $('assignment-prev').disabled = assignmentPage <= 1;
        $('assignment-next').disabled = !assignmentHasNext;
        describeAssignmentNode();
    } catch (error) {
        if (generation !== assignmentNodeGeneration || shipment !== assignmentShipment) return;
        assignmentOptions = [];
        $('assignment-node').replaceChildren(new Option('로거 목록을 불러오지 못했습니다.', ''));
        $('assignment-prev').disabled = $('assignment-next').disabled = true;
        setText('assignment-page-info', '');
        setText('assignment-node-note', error.message + ' 로거 검색으로 다시 시도하세요.');
        renderAssignmentControl();
    }
}
function renderAssignmentState(data){
    assignmentSnapshot=data;const command=data.command,shipment=data.shipment;
    $('assignment-invoice').textContent='선택 송장: '+(shipment.tracking_number||shipment.shipment_id);
    const config=command?.payload?.config;
    const interval=config?.interval_s??shipment.interval_s??600;
    $('assignment-config').textContent=command&&!config?'이전 배정에는 측정 설정 전송 기록이 없습니다.':'요청 측정 설정 · '+interval+'초 / '+(config?.temp_low_c??shipment.min_temp)+' ~ '+(config?.temp_high_c??shipment.max_temp)+' ℃'+(!config&&shipment.interval_s==null?' · 기존 송장 신규 배정 시 600초 적용':'');
    const applied=data.start_event?.payload;
    $('assignment-applied-config').textContent=applied?'출하 시작 보고 · '+loggerRaw(applied.interval_s)+'초 / 온도 하한 '+loggerRaw(applied.temp_low_c)+' ℃ / 상한 '+loggerRaw(applied.temp_high_c)+' ℃':'출하 시작 알림에서 실제 적용 설정을 확인합니다.';
    let label='로거 미지정';
    if(command)label=command.state==='PENDING'?(command.attempt_count===0?'전송 대기':command.last_broker_ack_at?'브로커 접수 확인 · 허브 결과 대기':'전송 시도 · 허브 결과 대기'):assignmentLabels[command.state]||command.state;
    if(command?.state==='APPLIED'&&command.start_received_at)label='출하 시작 확인 · 운송 중';
    if(command?.state==='CONFLICT'&&command.closed_at)label='배정 해제 · 출하 보고 확인 필요';
    if(shipment.status==='ARRIVED')label='입고 확인 · 기록 수집 중';
    if(['DELIVERED','COMPLETED'].includes(shipment.status))label='배송완료';
    $('assignment-state').textContent=label;
    $('assignment-state').classList.toggle('error',command?.state==='FAILED'||command?.state==='CONFLICT');
    if(command&&(!assignmentDraft||command.cmd_id===assignmentDraft.request_id||command.state!=='FAILED')){assignmentDraft=null;saveAssignmentDraft();}
    const rows=command?[
        ['지정 로거',command.hub_id+' / 로거 ID '+command.node_id],
        ['전송 요청',backupTime(command.created_at)],['전송 시도',String(command.attempt_count)+'회'],
        ['브로커 접수 확인',backupTime(command.last_broker_ack_at)],['허브 결과 수신',backupTime(command.result_received_at)],
        ['출하 시작 알림 수신',backupTime(command.start_received_at)],
        ...(command.state==='PENDING'?[['다음 재시도 예정',backupTime(command.next_attempt_at)]]:[])]:[];
    const fragment=document.createDocumentFragment();for(const [label,value]of rows){const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=label;dd.textContent=value;fragment.append(dt,dd);}$('assignment-summary').replaceChildren(fragment);
    if(command?.state==='FAILED'){
        const reason=command.latest_result?.reason;assignmentMessage((typeof reason==='string'?(assignmentReasons[reason]||reason):'허브에서 실패 결과를 보냈습니다.')+' 로거 상태를 확인한 뒤 다시 지정해주세요.',true);
    }else if(command?.state==='CONFLICT')assignmentMessage(command.attention_reason==='APPLIED_CONFIG_MISMATCH'?'허브가 보고한 실제 설정이 요청값과 다릅니다. ' +
        (command.closed_at ? '이 송장의 로거 배정은 해제됐습니다.' : '허브에서 실제 적용값을 확인해주세요.'):'서로 다른 적용 결과나 출하 알림이 도착했습니다. 배정 이력을 확인해야 하므로 자동 재전송을 중지했습니다.',true);
    else if(command?.state==='PENDING')assignmentMessage('전송 요청을 보관했습니다. 응답이 없으면 EC2에서 같은 요청으로 다시 보냅니다.');
    else if(['DELIVERED','COMPLETED'].includes(shipment.status))assignmentMessage('배송완료로 확인됐습니다. 확인 경로와 기록 수집 현황은 아래에서 확인하세요.');
    else if(shipment.status==='ARRIVED')assignmentMessage('허브의 returning 보고로 입고를 자동 확인했습니다. 전체 기록 수집 완료는 아직 확정되지 않았습니다.');
    else if(command?.state==='APPLIED')assignmentMessage(command.start_received_at?'허브의 출하 시작 알림을 확인했습니다.':'허브가 로거 배정을 적용했습니다. 출하 시작 알림을 기다립니다.');
    else if(shipment.status!=='CREATED')assignmentMessage('새로 생성한 송장에서 로거를 지정할 수 있습니다.');
    else if(assignmentDraft)assignmentMessage('이전 전송 요청의 저장 결과를 확인해야 합니다. ‘전송 결과 확인’을 눌러주세요.');
    else assignmentMessage('등록 로거를 선택하고 허브로 전송해주세요.');
    const history=data.history.map(item=>{const row=document.createElement('tr');for(const value of [backupTime(item.created_at),item.hub_id+' / '+item.node_id,assignmentLabels[item.state]||item.state,item.attempt_count+'회']){const cell=document.createElement('td');cell.textContent=value;row.append(cell);}return row;});
    if(history.length)$('assignment-history').replaceChildren(...history);else emptyRow($('assignment-history'),4,'전송 기록이 없습니다.');
    renderAssignmentControl();
}
async function loadShipmentAssignment(){
    const id=selectedShipmentId;if(assignmentShipment!==id)resetAssignmentSelection(id);
    const generation=++assignmentStateGeneration;
    try{const data=await fetchJSON('/api/shipments/'+encodeURIComponent(id)+'/logger-assignment');if(generation!==assignmentStateGeneration||id!==selectedShipmentId)return;renderAssignmentState(data);renderReleasePanel(data);}
    catch(error){if(generation!==assignmentStateGeneration||id!==selectedShipmentId)return;assignmentSnapshot=null;renderReleasePanel(null);assignmentMessage(error.message,true);renderAssignmentControl();}
}
$('assignment-node').addEventListener('change',describeAssignmentNode);
$('assignment-logger-query').addEventListener('submit',event=>{event.preventDefault();loadAssignmentNodes(1,true);});
$('assignment-prev').addEventListener('click',()=>loadAssignmentNodes(assignmentPage-1));
$('assignment-next').addEventListener('click',()=>loadAssignmentNodes(assignmentPage+1));
$('assignment-refresh').addEventListener('click',()=>{loadShipmentAssignment();loadAssignmentNodes(assignmentPage);});
$('assignment-send-form').addEventListener('submit',async event=>{
    event.preventDefault();if(assignmentSending)return;
    const id=selectedShipmentId;if(id!==assignmentShipment)return;
    if(assignmentSnapshot?.shipment?.status!=='CREATED'||(assignmentSnapshot.command&&assignmentSnapshot.command.state!=='FAILED'))return;
    if(!assignmentDraft){const node=selectedAssignmentNode();if(!node||!assignmentOptions.some(item=>item.hub_id===node.hub_id&&item.node_id===node.node_id&&item.available)){assignmentMessage('지정할 등록 로거를 선택해주세요.',true);return;}if(!globalThis.crypto?.randomUUID){assignmentMessage('FastAPI Dashboard 주소로 접속해주세요.',true);return;}assignmentDraft={request_id:crypto.randomUUID(),...node};saveAssignmentDraft();}
    const draft=assignmentDraft;assignmentSending=true;renderAssignmentControl();assignmentMessage('전송 요청을 저장하고 있습니다…');
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
    try{
        const response=await fetch(API_BASE+'/api/shipments/'+encodeURIComponent(id)+'/logger-assignment',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(draft),signal:controller.signal});
        const data=await response.json();if(id!==selectedShipmentId)return;
        if(!response.ok){if([403,409,422].includes(response.status)){assignmentDraft=null;saveAssignmentDraft();}throw new Error(typeof data.detail==='string'?data.detail:'전송 요청을 확인해주세요.');}
        assignmentDraft=null;saveAssignmentDraft();await loadShipmentAssignment();await loadAssignmentNodes(assignmentPage);
    }catch(error){if(id===selectedShipmentId)assignmentMessage((assignmentDraft?'저장 결과가 불확실합니다. 같은 요청으로 ‘전송 결과 확인’을 눌러주세요. ':'')+(error.name==='AbortError'?'응답이 늦어지고 있습니다.':error.message),true);}
    finally{clearTimeout(timer);assignmentSending=false;renderAssignmentControl();}
});
setInterval(()=>{if(!document.hidden&&assignmentShipment)loadAssignmentNodes(assignmentPage);},15000);

// Physical arrival is an explicit operator action; collection completeness stays unknown.
let arrivalShipment='',arrivalSnapshot=null,arrivalGeneration=0,arrivalSending=false,arrivalDraft=null;
const arrivalStoreKey=id=>'coldchain.arrival.v1.'+id;
function arrivalMessage(text,error=false){$('arrival-message').textContent=text;$('arrival-message').classList.toggle('error',error);}
function saveArrivalDraft(){try{if(arrivalDraft)sessionStorage.setItem(arrivalStoreKey(arrivalShipment),JSON.stringify(arrivalDraft));else sessionStorage.removeItem(arrivalStoreKey(arrivalShipment));}catch(_){}}
function resetArrival(id){
    arrivalShipment=id;arrivalSnapshot=null;arrivalDraft=null;$('arrival-form').reset();
    $('arrival-fields').disabled=true;$('arrival-submit').disabled=true;
    $('arrival-state').textContent='입고 상태 확인 중';$('arrival-collection').textContent='';$('arrival-hub').textContent='';arrivalMessage('');
    const kst=new Date(Date.now()+9*60*60*1000).toISOString().slice(0,19);
    $('arrival-form').elements.namedItem('arrived_at').value=kst;
    try{const draft=JSON.parse(sessionStorage.getItem(arrivalStoreKey(id))||'null');if(draft?.request_id&&draft?.arrived_at&&typeof draft.confirmed_by==='string')arrivalDraft=draft;}catch(_){}
    if(arrivalDraft){for(const name of ['confirmed_by','note'])$('arrival-form').elements.namedItem(name).value=arrivalDraft[name]||'';$('arrival-form').elements.namedItem('arrived_at').value=new Date(new Date(arrivalDraft.arrived_at).getTime()+9*60*60*1000).toISOString().slice(0,19);}
}
function arrivalControls(){
    const may=arrivalSnapshot?.enabled&&['IN_TRANSIT','ARRIVED'].includes(arrivalSnapshot?.shipment.status)&&!arrivalSnapshot?.arrival;
    $('arrival-fields').disabled=arrivalSending||!may||!!arrivalDraft;
    $('arrival-submit').disabled=arrivalSending||!may;
    $('arrival-submit').textContent=arrivalSending?'저장 결과 확인 중…':arrivalDraft?'같은 요청으로 저장 결과 확인':'입고 확인 저장';
    $('arrival-form').hidden=!!arrivalSnapshot?.arrival||(['DELIVERED','COMPLETED','CANCELLED'].includes(arrivalSnapshot?.shipment.status));
}
async function loadShipmentArrival(){
    const id=selectedShipmentId;if(arrivalShipment!==id)resetArrival(id);
    const generation=++arrivalGeneration;
    try{
        const data=await fetchJSON('/api/shipments/'+encodeURIComponent(id)+'/arrival');
        if(id!==selectedShipmentId||generation!==arrivalGeneration)return;
        arrivalSnapshot=data;const a=data.arrival,c=data.collection,h=data.hub,auto=data.hub_arrival;
        $('arrival-state').textContent=a?'배송완료 · 입고 확인 '+backupTime(a.arrived_at)+' · 확인자 '+a.confirmed_by:auto?'입고 확인 · 기록 수집 중 · 허브 '+auto.hub_id+' / 로거 ID '+auto.node_id+' · 최초 보고 수신 '+backupTime(auto.received_at):'입고 확인 기록 없음 · 배송 상태: '+statusLabel(data.shipment.status);
        $('arrival-collection').textContent='이 송장의 저장 원본 '+c.records+'건 · 배송 온도 반영 '+c.projected+'건 · 시각 미확정 '+c.untimed+'건 · 마지막 수신 '+backupTime(c.last_received_at)+' · 전체 수집 완료 여부: 미확정';
        $('arrival-hub').textContent=h?'허브 보고 상태 원본: '+loggerRaw(h.matching)+' · 미전송 보고 원본값: '+loggerRaw(h.unsent)+' · 상태 수신 '+backupTime(h.last_received_at)+(h.latest_retained?' (보존된 status)':''):'';
        if(a){arrivalDraft=null;saveArrivalDraft();arrivalMessage('입고 기록은 저장됐습니다. 늦게 도착하는 온도 기록은 계속 수집하며, 전체 수집 완료와 로거 해제는 별도 확인합니다.');}
        else if(auto)arrivalMessage('허브 입고 보고를 받았습니다. 배송을 완료하려면 담당자 확인을 저장하세요.');
        else if(!data.enabled)arrivalMessage('입고 저장 기능 준비가 필요합니다. run_tools의 12_ENABLE_SHIPMENT_ARRIVAL.cmd를 한 번 실행해주세요.');
        else if(arrivalDraft)arrivalMessage('이전 요청의 저장 결과를 확인하려면 같은 요청으로 저장 결과 확인을 누르세요.');
        else if(!['IN_TRANSIT','ARRIVED'].includes(data.shipment.status))arrivalMessage('운송 중인 송장에서 실제 입고를 확인할 수 있습니다.');
        else if(!arrivalSending)arrivalMessage('실제 입고 시각과 확인자 이름을 입력하고 입고 확인을 저장하세요.');
        arrivalControls();
    }catch(error){if(id!==selectedShipmentId||generation!==arrivalGeneration)return;arrivalSnapshot=null;arrivalMessage(error.message,true);arrivalControls();}
}
$('arrival-refresh').addEventListener('click',loadShipmentArrival);
$('arrival-form').addEventListener('submit',async event=>{
    event.preventDefault();if(arrivalSending||arrivalShipment!==selectedShipmentId||!arrivalSnapshot?.enabled||!['IN_TRANSIT','ARRIVED'].includes(arrivalSnapshot.shipment.status))return;
    if(!arrivalDraft){
        if(!$('arrival-form').reportValidity())return;
        const fields=Object.fromEntries(new FormData($('arrival-form')));
        if(!globalThis.crypto?.randomUUID){arrivalMessage('FastAPI Dashboard 주소로 접속해주세요.',true);return;}
        arrivalDraft={request_id:crypto.randomUUID(),arrived_at:fields.arrived_at+'+09:00',confirmed_by:String(fields.confirmed_by).trim(),note:String(fields.note||'').trim()};saveArrivalDraft();
    }
    const id=arrivalShipment,body=arrivalDraft;arrivalSending=true;arrivalControls();arrivalMessage('담당자 입고 확인을 저장하고 있습니다…');
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
    try{
        const response=await fetch(API_BASE+'/api/shipments/'+encodeURIComponent(id)+'/arrival',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:controller.signal});
        const data=await response.json();if(id!==selectedShipmentId)return;
        if(!response.ok){if([403,409,422].includes(response.status)){arrivalDraft=null;saveArrivalDraft();}throw new Error(typeof data.detail==='string'?data.detail:'입고 확인 저장 결과를 확인해주세요.');}
        arrivalDraft=null;saveArrivalDraft();await loadShipmentArrival();await loadShipmentInfo();loadViewer('shipment',viewers.shipment.page||1);
    }catch(error){if(id===selectedShipmentId)arrivalMessage((arrivalDraft?'저장 결과가 불확실합니다. 같은 요청으로 다시 확인해주세요. ':'')+(error.name==='AbortError'?'응답이 늦어지고 있습니다.':error.message),true);}
    finally{clearTimeout(timer);arrivalSending=false;if(id===selectedShipmentId)arrivalControls();}
});
