const form = document.querySelector('#booking')
const fields = form.elements
const get = (id) => document.getElementById(id)
const saleSuccess = get('sale-success')
const saleCancel = get('sale-cancel')
const saleCancelForm = get('sale-cancel-form')
const saleCancelReason = get('sale-cancel-reason')
const saleCancelConfirm = get('sale-cancel-confirm')
const saleCancelBack = get('sale-cancel-back')
let saleCancellation = null
const statusLabels = {new: 'New', confirmed: 'Xác nhận phỏng vấn', cancelled: 'Hủy', false: 'False', result_ready: 'Đã có kết quả'}
const updateStatuses = ['confirmed', 'cancelled', 'false', 'result_ready']
const timeZone = 'Asia/Ho_Chi_Minh'
const today = new Intl.DateTimeFormat('sv-SE', {timeZone}).format(new Date())
const dayFormat = new Intl.DateTimeFormat('vi-VN', {weekday: 'long', timeZone})
const dateFormat = new Intl.DateTimeFormat('vi-VN', {dateStyle: 'short', timeZone})
const dateTimeFormat = new Intl.DateTimeFormat('vi-VN', {dateStyle: 'short', timeStyle: 'short', timeZone})
const saleWeekdays = ['CN', 'T2', 'T3', 'T4', 'T5', 'T6', 'T7']
const saleDayFormat = new Intl.DateTimeFormat('vi-VN', {day: '2-digit', month: '2-digit', timeZone})
const saleHistoryDate = new Intl.DateTimeFormat('vi-VN', {day: '2-digit', month: '2-digit', year: 'numeric', timeZone})
const expandedSaleHistory = new Set()
let offset = 0
let selection = null
let selectedSaleDay = null
let bookings = []
let schedule = []
let capacitySlots = []
let capacityDeltas = new Map()
let capacityRequest = null
let operationsExportRequest = null
let expandedOperationId = null
let role = null
let sessionRevision = 0
let bookingsRevision = 0
let loadingBookings = false
let stopTeacherUpdates = null
let teacherRefreshQueued = false
const teacherCaseBooking = new WeakMap()

async function api(path, body, download = false) {
  const revision = sessionRevision
  const options = body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
  }
  const response = await fetch('/api/' + path, options)
  if (response.ok && download) return response
  const data = await response.json()
  if (!response.ok) {
    if (response.status === 401 && path !== 'login' && revision === sessionRevision) showRole(null)
    throw Object.assign(new Error(data.error), {code: data.code})
  }
  return data
}

function announce(text, error = false) {
  get('message').textContent = text
  get('message').classList.toggle('error', error)
}

function time(minutes) {
  return [Math.floor(minutes / 60), minutes % 60].map(value => String(value).padStart(2, '0')).join(':')
}

function dateAt(index) {
  const day = new Date(today + 'T12:00:00+07:00')
  day.setUTCDate(day.getUTCDate() + index)
  return day
}

function slotText(slot) {
  return time(slot.start) + '–' + time(slot.end) + ' · ' + dateFormat.format(new Date(slot.date + 'T12:00:00+07:00'))
}

function bookingStatus(booking) {
  return booking.status ?? 'new'
}

function statusBadge(booking) {
  const badge = document.createElement('span')
  badge.className = 'status'
  badge.dataset.status = bookingStatus(booking)
  badge.textContent = statusLabels[badge.dataset.status]
  return badge
}

function resultByline(result) {
  return result.teacherName + ' · ' + dateTimeFormat.format(new Date(result.submittedAt))
}

function appendInterviewResult(container, result) {
  if (!result) return
  const section = document.createElement('section')
  section.className = 'interview-result'
  const title = document.createElement('h3')
  title.textContent = 'Kết quả phỏng vấn'
  const text = document.createElement('p')
  text.textContent = result.text
  const byline = document.createElement('small')
  byline.textContent = resultByline(result)
  section.append(title, text, byline)
  container.append(section)
}

function appendHistoryDetails(container, booking, timeline = null) {
  const status = bookingStatus(booking)
  const times = [
    ['Giờ đặt lịch', booking.createdAt],
    [{confirmed: 'Giờ xác nhận', cancelled: 'Giờ hủy', false: 'Giờ chuyển False', result_ready: 'Giờ có kết quả'}[status], booking.handledAt]
  ]
  for (const [label, value] of times) {
    if (!label || !value) continue
    const detail = document.createElement('span')
    detail.textContent = label + ': ' + dateTimeFormat.format(new Date(value))
    container.append(detail)
  }
  if (status === 'cancelled' && booking.cancelReason) {
    const reason = document.createElement('span')
    reason.className = 'cancel-reason'
    reason.textContent = 'Lý do hủy: ' + booking.cancelReason
    container.append(reason)
  }
  if (booking.statusHistory?.length) {
    const history = document.createElement('details')
    const summary = document.createElement('summary')
    summary.textContent = 'Lịch sử trạng thái'
    const list = document.createElement('ul')
    for (const event of [...booking.statusHistory].reverse()) {
      const entry = document.createElement('li')
      entry.textContent = statusLabels[event.previousStatus] + ' → ' + statusLabels[event.status]
        + ' · ' + dateTimeFormat.format(new Date(event.handledAt))
      const actor = {sale: 'Sale đặt lịch', operations: 'CTV Vận hành', teacher: 'GV Demo'}[event.actorRole]
      if (actor) {
        const label = document.createElement('strong')
        label.textContent = actor
        entry.append(' · ', label)
      }
      if (event.cancelReason) entry.append(' · Lý do: ' + event.cancelReason)
      list.append(entry)
    }
    if (timeline) history.open = true
    history.append(summary, list)
    ;(timeline ?? container).append(history)
  }
}

function slotStarted(slot, now = new Date()) {
  return new Date(slot.date + 'T' + time(slot.start) + ':00+07:00') <= now
}

function slotAvailability(slot, now) {
  if (!slot) return {label: 'Chưa có lịch', selectable: false}
  if (slotStarted(slot, now)) return {label: 'Đã qua giờ', selectable: true}
  return slot.remaining > 0
    ? {label: 'Còn ' + slot.remaining + ' slot', selectable: true}
    : {label: 'Hết slot', selectable: false}
}

function renderHistory(bookings) {
  get('count').textContent = '(' + bookings.length + ')'
  const records = get('records')
  if (!bookings.length) {
    const row = document.createElement('tr')
    const cell = document.createElement('td')
    cell.colSpan = 5
    cell.className = 'sale-history-empty'
    cell.textContent = 'Chưa có lịch phỏng vấn.'
    row.append(cell)
    records.replaceChildren(row)
    return
  }

  const rows = document.createDocumentFragment()
  for (const saved of [...bookings].reverse()) {
    const row = document.createElement('tr')
    row.className = 'sale-history-row'
    const detailsRow = document.createElement('tr')
    detailsRow.id = 'sale-history-details-' + saved.id
    detailsRow.className = 'sale-history-detail'
    detailsRow.hidden = !expandedSaleHistory.has(saved.id)

    const name = document.createElement('th')
    name.scope = 'row'
    const toggle = document.createElement('button')
    toggle.type = 'button'
    toggle.id = 'sale-history-toggle-' + saved.id
    toggle.className = 'sale-history-toggle'
    toggle.textContent = saved.student
    toggle.setAttribute('aria-label', 'Chi tiết lịch của ' + saved.student)
    toggle.setAttribute('aria-controls', detailsRow.id)
    toggle.setAttribute('aria-expanded', String(!detailsRow.hidden))
    toggle.addEventListener('click', () => {
      detailsRow.hidden = !detailsRow.hidden
      if (detailsRow.hidden) expandedSaleHistory.delete(saved.id)
      else expandedSaleHistory.add(saved.id)
      toggle.setAttribute('aria-expanded', String(!detailsRow.hidden))
    })
    name.append(toggle)

    const appointment = document.createElement('td')
    appointment.dataset.label = 'Thời gian'
    const datetime = document.createElement('div')
    datetime.className = 'sale-history-datetime'
    const withIcon = (icon, value) => {
      const part = document.createElement('span')
      const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
      svg.setAttribute('class', 'sale-icon')
      svg.setAttribute('aria-hidden', 'true')
      const use = document.createElementNS('http://www.w3.org/2000/svg', 'use')
      use.setAttribute('href', '#sale-icon-' + icon)
      svg.append(use)
      part.append(svg, value)
      return part
    }
    const day = new Date(saved.date + 'T12:00:00+07:00')
    datetime.append(withIcon('calendar', saleWeekdays[day.getUTCDay()] + ', ' + saleHistoryDate.format(day)),
      withIcon('clock', time(saved.start) + ' – ' + time(saved.end)))
    appointment.append(datetime)

    const program = document.createElement('td')
    program.dataset.label = 'Chương trình'
    program.textContent = saved.program
    const status = document.createElement('td')
    status.dataset.label = 'Trạng thái'
    const badge = statusBadge(saved)
    badge.textContent = {new: 'Chờ xác nhận', confirmed: 'Đã xác nhận', cancelled: 'Đã hủy'}[bookingStatus(saved)] ?? badge.textContent
    status.append(badge)
    const action = document.createElement('td')
    action.className = 'sale-history-action'
    if (bookingStatus(saved) !== 'cancelled') {
      const cancel = document.createElement('button')
      cancel.type = 'button'
      cancel.className = 'sale-history-cancel'
      cancel.textContent = 'Hủy'
      cancel.setAttribute('aria-label', 'Hủy lịch của ' + saved.student)
      cancel.addEventListener('click', () => openSaleCancel(saved))
      action.append(cancel)
    }
    row.append(name, appointment, program, status, action)

    const detailCell = document.createElement('td')
    detailCell.colSpan = 5
    const detail = document.createElement('div')
    detail.className = 'sale-history-info'
    const contact = document.createElement('span')
    contact.textContent = 'SĐT: ' + saved.phone + ' · GV ' + saved.teacher + ' · ' + saved.duration + ' phút'
    detail.append(contact)
    if (saved.note) {
      const note = document.createElement('span')
      note.textContent = 'Ghi chú: ' + saved.note
      detail.append(note)
    }
    appendHistoryDetails(detail, saved)
    appendInterviewResult(detail, saved.teacherResult)
    detailCell.append(detail)
    detailsRow.append(detailCell)
    rows.append(row, detailsRow)
  }
  records.replaceChildren(rows)
}

function openSaleCancel(booking) {
  saleCancellation = booking
  saleCancelForm.reset()
  saleCancelReason.setCustomValidity('')
  saleCancelReason.readOnly = false
  saleCancelBack.disabled = false
  saleCancelConfirm.disabled = false
  saleCancelConfirm.textContent = 'Xác nhận hủy'
  get('sale-cancel-student').textContent = booking.student
  get('sale-cancel-slot').textContent = slotText(booking)
  get('sale-cancel-error').textContent = ''
  get('sale-history-message').textContent = ''
  saleCancel.showModal()
}

function searchText(value) {
  return String(value ?? '').normalize('NFD').replace(/\p{Mark}/gu, '').toLowerCase().replaceAll('đ', 'd')
}

function filterTeacherCases() {
  const keyword = searchText(get('teacher-search').value.trim())
  const status = get('teacher-filter').value
  const cases = get('teacher-cases').children
  let shown = 0
  for (const entry of cases) {
    entry.hidden = !entry.dataset.student.includes(keyword) || Boolean(status && status !== entry.dataset.status)
    if (!entry.hidden) shown++
  }
  const empty = get('teacher-empty')
  empty.hidden = shown > 0
  empty.textContent = cases.length
    ? 'Không tìm thấy lịch phù hợp.'
    : 'Bạn chưa có lịch được phân.'
}

function createTeacherCase(booking) {
  const entry = get('teacher-case-template').content.firstElementChild.cloneNode(true)
  entry.dataset.id = booking.id
  entry.dataset.student = searchText(booking.student)
  entry.querySelector('.teacher-case-student').textContent = booking.student
  entry.querySelector('.teacher-case-appointment').textContent = slotText(booking) + ' · ' + booking.program
  const note = entry.querySelector('.teacher-case-note')
  note.hidden = !booking.note
  note.textContent = 'Ghi chú: ' + booking.note
  const savedAt = entry.querySelector('.teacher-case-submitted')
  const badge = entry.querySelector('.teacher-case-status')
  const editor = entry.querySelector('form')
  const text = editor.querySelector('textarea')
  const submit = editor.querySelector('button')
  const errorMessage = editor.querySelector('.message')
  const updateButton = () => {
    submit.disabled = text.disabled || !text.value.trim() || text.value.trim() === booking.teacherResult?.text
  }
  function showResult() {
    const result = booking.teacherResult
    entry.dataset.status = result ? 'sent' : 'pending'
    badge.dataset.status = entry.dataset.status
    badge.textContent = result ? 'Đã gửi' : 'Chưa gửi'
    savedAt.hidden = !result
    savedAt.textContent = result ? 'Lần gửi gần nhất · ' + resultByline(result) : ''
    text.value = result?.text ?? ''
    submit.textContent = result ? 'Lưu chỉnh sửa' : 'Gửi kết quả'
  }
  showResult()
  updateButton()
  text.addEventListener('input', updateButton)
  editor.addEventListener('submit', async event => {
    event.preventDefault()
    if (submit.disabled) return
    const revision = sessionRevision
    const result = text.value.trim()
    const message = get('teacher-message')
    message.textContent = ''
    errorMessage.textContent = ''
    text.disabled = true
    editor.setAttribute('aria-busy', 'true')
    submit.textContent = 'Đang gửi…'
    updateButton()
    try {
      const saved = await api('bookings/teacher-result', {
        id: booking.id, result, expected: booking.teacherResult?.submittedAt ?? null,
      })
      if (revision !== sessionRevision) return
      Object.assign(booking, saved)
      showResult()
      filterTeacherCases()
      message.classList.remove('error')
      message.textContent = 'Đã gửi kết quả cho Sale và CTV.'
      if (entry.hidden) get('teacher-filter').focus()
    } catch (error) {
      if (revision === sessionRevision) errorMessage.textContent = error.message
    } finally {
      text.disabled = false
      editor.removeAttribute('aria-busy')
      submit.textContent = booking.teacherResult ? 'Lưu chỉnh sửa' : 'Gửi kết quả'
      updateButton()
    if (revision === sessionRevision && teacherRefreshQueued) refreshTeacherBookings()
    }
  })
  return entry
}

function renderTeacherCases() {
  const records = get('teacher-cases')
  const openId = records.querySelector('details[open]')?.dataset.id
  const currentBookings = new Map(bookings.map(booking => [booking.id, booking]))
  const reusable = new Map()
  for (const entry of Array.from(records.children)) {
    if (teacherCaseBooking.get(entry) === currentBookings.get(entry.dataset.id)) {
      reusable.set(entry.dataset.id, entry)
    } else {
      entry.remove()
    }
  }

  let next = records.firstElementChild
  for (const booking of [...bookings].reverse()) {
    const entry = reusable.get(booking.id) ?? createTeacherCase(booking)
    teacherCaseBooking.set(entry, booking)
    if (entry !== next) records.insertBefore(entry, next)
    if (booking.id === openId) entry.open = true
    next = entry.nextElementSibling
  }
  filterTeacherCases()
}

function renderOperations(bookings) {
  const filter = get('status-filter').value
  const query = get('operations-search').value.trim()
  const nameQuery = searchText(query)
  const phoneQuery = /^[+\d\s().-]+$/.test(query) ? query.replace(/\D/g, '') : ''
  const counts = {new: 0, confirmed: 0, result_ready: 0}
  const records = get('operations-records')
  const rows = document.createDocumentFragment()
  let collapseExpanded = null

  for (const booking of [...bookings].reverse()) {
    const status = bookingStatus(booking)
    if (status in counts) counts[status]++
    if (filter && status !== filter) continue
    if (query && !searchText(booking.student).includes(nameQuery)
      && !(phoneQuery && String(booking.phone ?? '').replace(/\D/g, '').includes(phoneQuery))) continue

    const row = document.createElement('tr')
    row.className = 'operations-record'
    const candidate = document.createElement('th')
    candidate.scope = 'row'
    const name = document.createElement('strong')
    name.textContent = booking.student
    const phone = document.createElement('span')
    phone.textContent = booking.phone
    candidate.append(name, phone)

    const appointment = document.createElement('td')
    appointment.dataset.label = 'Lịch hẹn'
    appointment.textContent = slotText(booking)
    const program = document.createElement('td')
    program.dataset.label = 'Chương trình'
    program.textContent = booking.program
    const teacherName = booking.assignedTeacher?.name
    if (status !== 'cancelled') {
      const assigned = document.createElement('small')
      assigned.className = 'operations-assigned-teacher'
      if (teacherName) {
        const teacher = document.createElement('strong')
        teacher.className = 'operations-teacher-name'
        teacher.textContent = teacherName
        assigned.append(teacher)
      } else {
        assigned.textContent = 'Chưa phân công'
      }
      program.append(assigned)
    }
    const statusCell = document.createElement('td')
    statusCell.dataset.label = 'Trạng thái'
    const badge = statusBadge(booking)
    if (status === 'new') badge.textContent = 'Chờ xác nhận'
    statusCell.append(badge)
    const action = document.createElement('td')
    action.className = 'operations-action'

    const panel = document.createElement('tr')
    panel.className = 'operations-detail'
    panel.id = 'operation-detail-' + booking.id
    const assignment = createOperationsAssignment(booking)
    const toggle = document.createElement('button')
    toggle.type = 'button'
    toggle.id = 'operation-toggle-' + booking.id
    toggle.className = 'operations-detail-button'
    toggle.textContent = 'Chi tiết'
    toggle.setAttribute('aria-label', 'Chi tiết lịch của ' + booking.student)
    toggle.setAttribute('aria-controls', panel.id)
    function setExpanded(expanded) {
      panel.hidden = !expanded
      row.classList.toggle('is-expanded', expanded)
      toggle.setAttribute('aria-expanded', String(expanded))
    }
    const collapse = () => setExpanded(false)
    setExpanded(booking.id === expandedOperationId)
    if (!panel.hidden) collapseExpanded = collapse
    toggle.addEventListener('click', () => {
      const opening = panel.hidden
      collapseExpanded?.()
      expandedOperationId = opening ? booking.id : null
      collapseExpanded = opening ? collapse : null
      if (opening) {
        setExpanded(true)
        assignment.load()
        toggle.scrollIntoView({block: 'nearest', inline: 'nearest'})
      }
    })
    action.append(toggle)
    row.append(candidate, appointment, program, statusCell, action)

    const content = document.createElement('td')
    content.colSpan = 5
    const details = document.createElement('div')
    details.className = 'operations-detail-body'
    const info = document.createElement('div')
    info.className = 'operations-history'
    if (!booking.statusHistory?.length) {
      const title = document.createElement('h3')
      title.textContent = 'Lịch sử trạng thái'
      const empty = document.createElement('p')
      empty.textContent = 'Chưa có lần chuyển trạng thái.'
      info.append(title, empty)
    }
    const metadata = document.createElement('div')
    metadata.className = 'operations-metadata'
    const teacher = document.createElement('span')
    teacher.append('Giáo viên: ')
    if (teacherName) {
      const assigned = document.createElement('strong')
      assigned.className = 'operations-teacher-name'
      assigned.textContent = teacherName
      teacher.append(assigned)
    } else {
      teacher.append(booking.teacher)
    }
    teacher.append(' · ' + booking.duration + ' phút')
    metadata.append(teacher)
    if (booking.note) {
      const note = document.createElement('span')
      note.textContent = 'Ghi chú: ' + booking.note
      metadata.append(note)
    }
    appendHistoryDetails(metadata, booking, info)
    info.append(metadata)
    appendInterviewResult(info, booking.teacherResult)
    info.append(assignment.history)
    const controls = document.createElement('div')
    controls.className = 'operations-detail-controls'
    controls.append(assignment.editor, createOperationsEditor(booking, status))
    details.append(info, controls)
    content.append(details)
    panel.append(content)
    rows.append(row, panel)
    if (!panel.hidden) assignment.load()
  }

  get('operations-total').textContent = bookings.length
  get('operations-pending').textContent = counts.new
  get('operations-confirmed').textContent = counts.confirmed
  get('operations-result').textContent = counts.result_ready

  get('operations-export').disabled = !rows.childElementCount || Boolean(operationsExportRequest)
  if (!rows.childElementCount) {
    const empty = document.createElement('tr')
    empty.className = 'operations-empty'
    const cell = document.createElement('td')
    cell.colSpan = 5
    cell.textContent = filter || query ? 'Không tìm thấy lịch phù hợp.' : 'Sale chưa đặt lịch phỏng vấn nào.'
    empty.append(cell)
    rows.append(empty)
  }
  records.replaceChildren(rows)
}

function createOperationsAssignment(booking) {
  const editor = document.createElement('form')
  editor.className = 'operations-editor operations-assignment'
  const label = document.createElement('label')
  label.textContent = 'Phân công giáo viên'
  const select = document.createElement('select')
  select.setAttribute('aria-label', 'Phân công giáo viên cho ' + booking.student)
  select.disabled = true
  select.add(new Option('Chọn giáo viên', ''))
  label.append(select)
  const save = document.createElement('button')
  save.type = 'submit'
  save.className = 'primary'
  const notice = document.createElement('p')
  notice.className = 'message'
  notice.setAttribute('role', 'status')
  editor.append(label, save, notice)
  editor.hidden = bookingStatus(booking) === 'cancelled'
  const history = document.createElement('section')
  history.className = 'operations-assignment-history'
  const historyTitle = document.createElement('h3')
  historyTitle.textContent = 'Nhật ký phân công'
  const historyContent = document.createElement('div')
  historyContent.textContent = 'Đang tải nhật ký…'
  history.append(historyTitle, historyContent)

  let assignedCode = booking.assignedTeacher?.code ?? ''
  let loading = false
  let saving = false
  const updateSave = () => {
    save.disabled = select.disabled || saving || select.value === assignedCode
    save.textContent = saving ? 'Đang lưu…' : 'Lưu phân công'
  }
  updateSave()
  async function load() {
    if (loading || saving) return
    const revision = sessionRevision
    loading = true
    select.disabled = true
    updateSave()
    notice.classList.remove('error')
    notice.textContent = 'Đang tải giáo viên đã đăng ký…'
    try {
      const result = await api('operations/teacher-options', {id: booking.id})
      if (revision !== sessionRevision || !editor.isConnected) return
      const events = result.history ?? []
      if (events.length) {
        const labels = {assigned: 'Phân công', reassigned: 'Đổi giáo viên',
          unassigned: 'Bỏ phân công', cancelled: 'Giải phóng do hủy lịch'}
        const list = document.createElement('ul')
        for (const event of events) {
          const item = document.createElement('li')
          const names = [event.previousTeacher, event.teacher].filter(Boolean).join(' → ')
          item.textContent = labels[event.action] + ': ' + names + ' · ' + dateTimeFormat.format(new Date(event.changedAt))
          list.append(item)
        }
        historyContent.replaceChildren(list)
      } else {
        historyContent.textContent = 'Chưa có thay đổi được ghi nhận.'
      }
      editor.hidden = result.cancelled
      assignedCode = result.assignedCode ?? ''
      select.replaceChildren(new Option(assignedCode ? 'Bỏ phân công' : 'Chọn giáo viên', ''))
      for (const teacher of result.teachers) {
        const option = new Option(teacher.name + (teacher.available ? '' : ' · Đã có lịch trùng giờ'), teacher.code)
        option.disabled = !teacher.available
        select.add(option)
      }
      select.value = assignedCode
      select.disabled = result.cancelled || (!assignedCode && !result.teachers.some(teacher => teacher.available))
      notice.textContent = result.cancelled ? 'Lịch đã hủy.'
        : !result.teachers.length ? 'Ca này chưa có danh sách giáo viên đăng ký.'
          : select.disabled ? 'Các giáo viên đăng ký đều đã có lịch trùng giờ.' : ''
    } catch (error) {
      if (revision !== sessionRevision || !editor.isConnected) return
      notice.classList.add('error')
      notice.textContent = error.message
      historyContent.textContent = 'Không tải được nhật ký phân công.'
    } finally {
      loading = false
      updateSave()
    }
  }

  select.addEventListener('change', updateSave)
  editor.addEventListener('submit', async (event) => {
    event.preventDefault()
    if (save.disabled) return
    const revision = sessionRevision
    const teacherCode = select.value || null
    saving = true
    select.disabled = true
    updateSave()
    notice.textContent = ''
    try {
      const result = await api('bookings/assignment', {id: booking.id, teacherCode})
      if (revision !== sessionRevision) return
      assignedCode = result.assignedTeacher?.code ?? ''
      const message = get('operations-message')
      message.classList.remove('error')
      message.textContent = result.assignedTeacher
        ? 'Đã phân ' + result.assignedTeacher.name + ' cho lịch của ' + booking.student + '.'
        : 'Đã bỏ phân công lịch của ' + booking.student + '.'
      await loadBookings()
    } catch (error) {
      if (revision !== sessionRevision) return
      saving = false
      await load()
      if (revision === sessionRevision && editor.isConnected) {
        notice.classList.add('error')
        notice.textContent = error.message
      }
      return
    } finally {
      saving = false
      updateSave()
    }
    if (revision === sessionRevision && editor.isConnected) await load()
  })
  return {editor, history, load}
}

function createOperationsEditor(booking, currentStatus) {
  const editor = document.createElement('form')
  editor.className = 'operations-editor'
  const notice = document.createElement('p')
  notice.className = 'message error'
  notice.setAttribute('role', 'status')
  const label = document.createElement('label')
  label.textContent = 'Chuyển trạng thái'
  const select = document.createElement('select')
  select.required = true
  select.setAttribute('aria-label', 'Chuyển trạng thái lịch của ' + booking.student)
  select.append(new Option('Chọn trạng thái', ''))
  const options = updateStatuses.filter(status => status !== currentStatus)
  for (const status of options) {
    select.append(new Option(statusLabels[status], status))
  }
  label.append(select)
  const reasonLabel = document.createElement('label')
  reasonLabel.textContent = 'Lý do hủy'
  reasonLabel.hidden = true
  const reason = document.createElement('textarea')
  reason.rows = 2
  reason.maxLength = 500
  reason.disabled = true
  reasonLabel.append(reason)
  select.addEventListener('change', () => {
    const cancelling = select.value === 'cancelled'
    reasonLabel.hidden = !cancelling
    reason.disabled = !cancelling
    reason.required = cancelling
    reason.setCustomValidity('')
  })
  reason.addEventListener('input', () => reason.setCustomValidity(''))
  const save = document.createElement('button')
  save.type = 'submit'
  save.className = 'primary'
  save.textContent = 'Cập nhật'
  editor.append(label, save, reasonLabel, notice)
  editor.addEventListener('submit', async (event) => {
    event.preventDefault()
    const status = select.value
    if (!options.includes(status)) return
    const cancelReason = reason.value.trim()
    if (status === 'cancelled' && !cancelReason) {
      reason.setCustomValidity('Vui lòng nhập lý do hủy.')
      reason.reportValidity()
      return
    }
    save.disabled = true
    notice.textContent = ''
    const revision = sessionRevision
    const message = get('operations-message')
    try {
      await api('bookings/status', {id: booking.id, status, cancelReason})
      if (revision !== sessionRevision) return
      message.textContent = 'Đã cập nhật lịch của ' + booking.student + ' sang ' + statusLabels[status] + '.'
      message.classList.remove('error')
      await loadBookings()
      if (revision === sessionRevision && !get('operations-bookings').hidden) {
        const toggle = get('operation-toggle-' + booking.id)
        if (toggle) toggle.focus()
        else get('status-filter').focus()
      }
    } catch (error) {
      if (revision === sessionRevision) notice.textContent = error.message
    } finally {
      save.disabled = false
    }
  })
  return editor
}

function renderView() {
  const showCapacity = role === 'operations' && location.hash === '#van-hanh-ca'
  const isTeacher = role === 'teacher'
  const teacherLogin = !role && location.hash === '#gv-demo'
  const hash = role === 'operations' ? (showCapacity ? '#van-hanh-ca' : '#van-hanh')
    : role === 'sale' ? '#sale' : (isTeacher || teacherLogin) ? '#gv-demo' : '#dang-nhap'
  if (location.hash !== hash) history.replaceState(null, '', hash)
  if (teacherLogin) get('login-role-teacher').checked = true
  const isOperations = role === 'operations'
  document.body.classList.toggle('operations-theme', isOperations)
  get('operations-navigation').hidden = !isOperations
  get('operations-title-icon').setAttribute('href', showCapacity ? '#ops-icon-people' : '#ops-icon-calendar')
  get('operations-view').hidden = !isOperations
  get('operations-title').textContent = showCapacity ? 'Ca giáo viên đăng ký' : 'Lịch phỏng vấn'
  get('operations-description').textContent = showCapacity
    ? 'Xem số giáo viên đăng ký và lượt còn đặt được theo từng khung giờ.'
    : 'Theo dõi và xử lý lịch phỏng vấn đã đặt.'
  get('operations-bookings').hidden = showCapacity
  get('operations-capacity').hidden = !showCapacity
  const activeLink = get(showCapacity ? 'operations-capacity-link' : 'operations-bookings-link')
  const inactiveLink = get(showCapacity ? 'operations-bookings-link' : 'operations-capacity-link')
  activeLink.setAttribute('aria-current', 'page')
  inactiveLink.removeAttribute('aria-current')
  const isSale = role === 'sale'
  document.body.classList.toggle('login-theme', !role)
  get('sale-nav-label').hidden = isOperations
  get('sale-view').hidden = !isSale
  get('teacher-view').hidden = !isTeacher
  get('login-view').hidden = Boolean(role)
  get('account').hidden = !role
  get('role-label').textContent = {operations: 'CTV Vận hành', sale: 'Sale', teacher: 'GV Demo'}[role] ?? ''
  if (showCapacity) loadCapacity()
}

function showRole(nextRole) {
  stopTeacherUpdates?.()
  stopTeacherUpdates = null
  teacherRefreshQueued = false
  sessionRevision++
  role = nextRole
  loadingBookings = false
  if (saleSuccess.open) saleSuccess.close()
  if (saleCancel.open) saleCancel.close()
  saleCancellation = null
  get('sale-history-message').textContent = ''
  bookings = []
  schedule = []
  capacitySlots = []
  capacityDeltas = new Map()
  capacityRequest = null
  selection = null
  selectedSaleDay = null
  expandedSaleHistory.clear()
  offset = 0
  form.reset()
  fields.student.setCustomValidity('')
  fields.phone.setCustomValidity('')
  fields.note.setCustomValidity('')
  expandedOperationId = null
  get('operations-search').value = ''
  get('status-filter').value = ''
  operationsExportRequest = null
  get('operations-export').disabled = true
  get('operations-export').removeAttribute('aria-busy')
  get('operations-export-label').textContent = 'Xuất Excel'
  get('operations-message').textContent = ''
  get('operations-account-message').textContent = ''
  announce('')
  get('records').replaceChildren()
  get('operations-records').replaceChildren()
  get('teacher-search').value = ''
  get('teacher-filter').value = ''
  get('teacher-cases').replaceChildren()
  get('teacher-message').textContent = ''
  get('teacher-refresh').disabled = false
  get('capacity-day').replaceChildren(new Option('Tất cả ngày', ''))
  get('capacity-rows').replaceChildren()
  get('capacity-grid').hidden = true
  get('capacity-message').textContent = ''
  get('capacity-refresh').disabled = false
  renderView()
  refresh()
  if (role === 'teacher') stopTeacherUpdates = startTeacherUpdates()
}

function capacityKey(slot) {
  return [slot.date, slot.start, slot.end].join('/')
}

function renderCapacity() {
  const filter = get('capacity-day')
  const dates = [...new Set(capacitySlots.map(slot => slot.date))]
  const selected = dates.includes(filter.value) ? filter.value : ''
  filter.replaceChildren(new Option('Tất cả ngày', ''), ...dates.map(date =>
    new Option(dateFormat.format(new Date(date + 'T12:00:00+07:00')), date)
  ))
  filter.value = selected
  const rows = document.createDocumentFragment()
  for (const slot of capacitySlots) {
    if (selected && slot.date !== selected) continue
    const row = document.createElement('tr')
    const day = document.createElement('td')
    day.textContent = dateFormat.format(new Date(slot.date + 'T12:00:00+07:00'))
    const hours = document.createElement('th')
    hours.scope = 'row'
    hours.textContent = time(slot.start) + '–' + time(slot.end)
    row.append(day, hours)
    for (const key of ['registered', 'capacity', 'booked', 'remaining']) {
      const cell = document.createElement('td')
      cell.textContent = String(slot[key])
      const difference = capacityDeltas.get(capacityKey(slot))?.[key]
      if (difference) {
        const delta = document.createElement('small')
        delta.className = 'capacity-delta'
        delta.textContent = (difference > 0 ? '+' : '') + difference + ' so với lần trước'
        cell.append(delta)
      }
      row.append(cell)
    }
    const status = document.createElement('td')
    status.className = slot.closed ? 'capacity-closed' : slot.remaining ? 'capacity-open' : 'capacity-full'
    status.textContent = slot.closed ? 'Đã qua giờ' : slot.remaining ? 'Còn chỗ' : 'Hết lượt'
    row.append(status)
    rows.append(row)
  }
  get('capacity-rows').replaceChildren(rows)
  get('capacity-grid').hidden = !capacitySlots.length
}

async function loadCapacity() {
  if (role !== 'operations' || get('operations-capacity').hidden || capacityRequest) return
  const request = Symbol()
  capacityRequest = request
  const button = get('capacity-refresh')
  const message = get('capacity-message')
  button.disabled = true
  if (!capacitySlots.length) message.textContent = 'Đang tải lịch giáo viên…'
  try {
    const slots = await api('operations/slots')
    if (capacityRequest !== request) return
    const previous = new Map(capacitySlots.map(slot => [capacityKey(slot), slot]))
    capacityDeltas = new Map()
    for (const slot of slots) {
      const key = capacityKey(slot)
      const saved = previous.get(key)
      if (!saved) continue
      const deltas = {}
      for (const field of ['registered', 'capacity', 'booked', 'remaining']) {
        if (slot[field] !== saved[field]) deltas[field] = slot[field] - saved[field]
      }
      if (Object.keys(deltas).length) capacityDeltas.set(key, deltas)
    }
    capacitySlots = slots
    message.classList.remove('error')
    message.textContent = slots.length ? 'Cập nhật lúc ' + dateTimeFormat.format(new Date()) : 'Chưa có ca giáo viên đăng ký.'
    renderCapacity()
  } catch (error) {
    if (capacityRequest !== request) return
    message.classList.add('error')
    message.textContent = error.message
  } finally {
    if (capacityRequest === request) {
      capacityRequest = null
      button.disabled = false
    }
  }
}

function operationsEditing() {
  const panel = get('operations-records').querySelector('.operations-detail:not([hidden])')
  return panel?.querySelector('form:focus-within, .operations-assignment button:not(:disabled)')
    || panel?.querySelector('.operations-editor select[required]')?.value
}

function teacherSaving() {
  return Boolean(get('teacher-cases').querySelector('form[aria-busy=true]'))
}

function refreshTeacherBookings() {
  if (role !== 'teacher') return
  if (loadingBookings || teacherSaving()) {
    teacherRefreshQueued = true
    return
  }
  teacherRefreshQueued = false
  loadBookings(true)
}

function startTeacherUpdates() {
  let stopped = false
  let joined = false
  let disconnect
  let reconnect
  let lastRead = Date.now()

  const read = () => {
    lastRead = Date.now()
    refreshTeacherBookings()
  }
  const poll = setInterval(() => {
    if (!document.hidden && Date.now() - lastRead >= (joined ? 45000 : 3000)) read()
  }, 3000)
  const onVisibility = () => {
    if (!document.hidden) read()
  }
  document.addEventListener('visibilitychange', onVisibility)

  function connect(config) {
    if (stopped) return
    const endpoint = new URL('/realtime/v1/websocket', config.origin)
    endpoint.protocol = 'wss:'
    endpoint.searchParams.set('apikey', config.key)
    endpoint.searchParams.set('vsn', '1.0.0')
    const topic = 'realtime:' + config.topic
    const socket = new WebSocket(endpoint)
    const joinTimeout = setTimeout(() => socket.close(), 8000)
    let heartbeat
    let heartbeatRef
    let nextRef = 1
    const send = (topic, event, payload, ref, joinRef = null) => {
      socket.send(JSON.stringify({topic, event, payload, ref, join_ref: joinRef}))
    }
    disconnect = () => {
      clearTimeout(joinTimeout)
      clearInterval(heartbeat)
      socket.close()
    }
    socket.addEventListener('open', () => {
      if (stopped) return
      send(topic, 'phx_join', {
        config: {broadcast: {ack: false, self: false}, presence: {enabled: false}, postgres_changes: [], private: false},
      }, '1', '1')
      heartbeat = setInterval(() => {
        if (heartbeatRef || socket.readyState !== WebSocket.OPEN) {
          socket.close()
          return
        }
        heartbeatRef = String(++nextRef)
        send('phoenix', 'heartbeat', {}, heartbeatRef)
      }, 24000)
    })
    socket.addEventListener('message', ({data}) => {
      if (stopped || typeof data !== 'string') return
      let message
      try {
        message = JSON.parse(data)
      } catch {
        return
      }
      if (message.topic === 'phoenix' && message.ref === heartbeatRef) heartbeatRef = null
      if (message.topic !== topic) return
      if (message.event === 'phx_reply' && message.ref === '1') {
        if (message.payload?.status !== 'ok') {
          socket.close()
          return
        }
        clearTimeout(joinTimeout)
        joined = true
        read()
      }
      if (message.event === 'phx_error' || message.event === 'phx_close') socket.close()
      if (joined && message.event === 'broadcast' && message.payload?.event === 'assignments_changed') read()
    })
    socket.addEventListener('close', () => {
      clearTimeout(joinTimeout)
      clearInterval(heartbeat)
      joined = false
      if (!stopped) reconnect = setTimeout(() => connect(config), 5000)
    })
  }

  api('teacher/updates').then(config => {
    if (config && !stopped) connect(config)
  }).catch(() => {
    // The scheduled refresh remains available when the live connection cannot start.
  })

  return () => {
    stopped = true
    clearInterval(poll)
    clearTimeout(reconnect)
    document.removeEventListener('visibilitychange', onVisibility)
    disconnect?.()
  }
}

async function loadBookings(background = false) {
  if (!role || (background && (loadingBookings || (role === 'operations' && operationsEditing())))) return
  const revision = sessionRevision
  const request = ++bookingsRevision
  loadingBookings = true
  try {
    const [result, slots] = await Promise.all([
      api('bookings'), role === 'sale' && !background ? api('slots') : null,
    ])
    if (revision !== sessionRevision || request !== bookingsRevision) return
    if (background && role === 'operations' && operationsEditing()) return
    if (role === 'teacher' && teacherSaving()) {
      teacherRefreshQueued = true
      return
    }
    const changed = JSON.stringify(result) !== JSON.stringify(bookings)
    const slotsChanged = slots && JSON.stringify(slots) !== JSON.stringify(schedule)
    if (role === 'teacher') {
      const prior = new Map(bookings.map(booking => [booking.id, booking]))
      bookings = result.map(booking => {
        const existing = prior.get(booking.id)
        return JSON.stringify(existing) === JSON.stringify(booking) ? existing : booking
      })
    } else {
      bookings = result
    }
    if (slots) schedule = slots
    if (changed || slotsChanged || (role === 'sale' && !background)) refresh()
  } catch (error) {
    if (revision !== sessionRevision || request !== bookingsRevision || background) return
    if (role === 'sale') announce(error.message, true)
    else {
      const message = get(role === 'teacher' ? 'teacher-message' : 'operations-message')
      message.textContent = error.message
      message.classList.add('error')
    }
  } finally {
    if (revision === sessionRevision && request === bookingsRevision) {
      loadingBookings = false
      if (teacherRefreshQueued) refreshTeacherBookings()
    }
  }
}

function renderSchedule() {
  const extra = [...new Set(schedule.map(slot => slot.end - slot.start))]
    .filter(duration => duration !== 20 && duration !== 30).sort((a, b) => a - b)
  const durations = ['', '20', '30', ...extra.map(String)]
  const durationSelect = fields.duration
  if (durations.join() !== Array.from(durationSelect.options, option => option.value).join()) {
    const selected = durationSelect.value
    durationSelect.replaceChildren(new Option('Chọn thời lượng', ''),
      ...durations.slice(1).map(value => new Option(value + ' phút', value)))
    durationSelect.value = durations.includes(selected) ? selected : ''
  }
  const ready = Boolean(fields.program.value && fields.teacher.value && durationSelect.value)
  const duration = Number(durationSelect.value)
  const matching = schedule.filter(slot => slot.end - slot.start === duration)
  const now = new Date()
  const selectedSlot = selection && matching.find(slot => slot.date === selection.date && slot.start === selection.start)
  if (selection && !slotAvailability(selectedSlot, now).selectable) selection = null

  const visible = ready && matching.length > 0
  get('hint').hidden = visible
  get('schedule').hidden = !visible
  get('hint').textContent = !ready ? 'Chọn chương trình, giáo viên và thời lượng để xem khung giờ.'
    : !schedule.length ? 'Chưa có dữ liệu lịch đăng ký của giáo viên.'
      : 'Chưa có ca đăng ký cho thời lượng này.'
  get('selection').textContent = selection ? 'Đã chọn ' + slotText(selection) : 'Chưa chọn khung giờ'
  if (!visible) return

  const days = Array.from({length: 7}, (_, index) => dateAt(offset + index))
  const dayKeys = days.map(day => day.toISOString().slice(0, 10))
  const dates = get('dates')
  const slots = get('slots')
  const active = document.activeElement
  const focusedId = dates.contains(active) || slots.contains(active) ? active.id : ''
  if (!dayKeys.includes(selectedSaleDay)) {
    selectedSaleDay = dayKeys.find(date => matching.some(slot => slot.date === date && slot.remaining > 0 && !slotStarted(slot, now)))
      ?? dayKeys.find(date => matching.some(slot => slot.date === date))
      ?? dayKeys[0]
  }

  get('previous').disabled = offset === 0
  get('next').disabled = !matching.some(slot => slot.date > dayKeys.at(-1))
  const dayButtons = days.map((day, index) => {
    const date = dayKeys[index]
    const button = document.createElement('button')
    button.type = 'button'
    button.id = 'sale-date-' + date
    const weekday = document.createElement('strong')
    weekday.textContent = saleWeekdays[day.getUTCDay()]
    const shortDate = document.createElement('span')
    shortDate.textContent = saleDayFormat.format(day).replace('-', '/')
    button.append(weekday, shortDate)
    button.setAttribute('aria-label', dayFormat.format(day) + ' ' + dateFormat.format(day))
    button.setAttribute('aria-pressed', String(date === selectedSaleDay))
    button.addEventListener('click', () => {
      if (date === selectedSaleDay) return
      selectedSaleDay = date
      selection = null
      announce('')
      renderSchedule()
    })
    return button
  })
  dates.replaceChildren(...dayButtons)

  const shown = matching.filter(slot => slot.date === selectedSaleDay)
    .sort((a, b) => a.start - b.start)
  if (!shown.length) {
    const empty = document.createElement('p')
    empty.className = 'empty sale-empty-day'
    empty.textContent = 'Ngày này chưa có ca cho thời lượng đã chọn.'
    slots.replaceChildren(empty)
  } else {
    slots.replaceChildren(...shown.map(entry => {
      const slot = {date: entry.date, start: entry.start, end: entry.end, teacher: fields.teacher.value}
      const availability = slotAvailability(entry, now)
      const button = document.createElement('button')
      button.type = 'button'
      button.id = 'sale-slot-' + entry.date + '-' + entry.start
      button.disabled = !availability.selectable
      button.dataset.status = !availability.selectable ? 'full' : slotStarted(entry, now) ? 'elapsed' : 'open'
      const start = document.createElement('strong')
      start.textContent = time(slot.start)
      const count = document.createElement('small')
      count.textContent = availability.label
      button.append(start, count)
      button.setAttribute('aria-label', slotText(slot) + ', ' + availability.label)
      button.setAttribute('aria-pressed', String(selection?.date === entry.date && selection.start === entry.start))
      button.addEventListener('click', () => {
        selection = slot
        get('selection').textContent = 'Đã chọn ' + slotText(slot)
        slots.querySelector('[aria-pressed="true"]')?.setAttribute('aria-pressed', 'false')
        button.setAttribute('aria-pressed', 'true')
        announce('')
      })
      return button
    }))
  }
  if (focusedId) get(focusedId)?.focus({preventScroll: true})
}

function refresh() {
  if (role === 'sale') {
    renderSchedule()
    renderHistory(bookings.filter(booking => !booking.occupied))
  }
  if (role === 'operations') renderOperations(bookings)
  if (role === 'teacher') renderTeacherCases()
}

for (const field of [fields.program, fields.teacher, fields.duration]) {
  field.addEventListener('change', () => {
    selection = null
    selectedSaleDay = null
    offset = 0
    announce('')
    refresh()
  })
}
for (const [id, step] of [['previous', -7], ['next', 7]]) {
  get(id).addEventListener('click', () => {
    offset += step
    selectedSaleDay = null
    selection = null
    announce('')
    renderSchedule()
  })
}

fields.student.addEventListener('input', () => fields.student.setCustomValidity(''))
fields.phone.addEventListener('input', () => fields.phone.setCustomValidity(''))
fields.note.addEventListener('input', () => fields.note.setCustomValidity(''))

form.addEventListener('submit', async (event) => {
  event.preventDefault()
  if (role !== 'sale') return
  if (selection && slotStarted(selection)) {
    window.alert('Đã quá giờ ca này. Vui lòng chọn ca khác.')
    return
  }
  const student = fields.student.value.trim()
  const phone = fields.phone.value.trim().replace(/[ .()-]/g, '')
  const note = fields.note.value.trim()
  fields.student.setCustomValidity(student ? '' : 'Nhập họ và tên học sinh.')
  fields.phone.setCustomValidity(/^(?:0|\+84)\d{9}$/.test(phone) ? '' : 'Nhập số điện thoại Việt Nam bắt đầu bằng 0 hoặc +84.')
  fields.note.setCustomValidity(note ? '' : 'Vui lòng nhập ghi chú trước khi đặt lịch.')
  if (!form.reportValidity()) return
  if (!selection) {
    announce('Chọn ngày và khung giờ phỏng vấn trước khi đặt lịch.', true)
    get('slots').querySelector('button:not(:disabled)')?.focus()
    return
  }

  const booking = {...selection, student, phone, program: fields.program.value, duration: Number(fields.duration.value), note}
  const submit = form.querySelector('[type=submit]')
  if (submit.disabled) return
  const revision = sessionRevision
  submit.disabled = true
  try {
    const saved = await api('bookings', booking)
    if (revision !== sessionRevision) return
    selection = null
    fields.student.value = ''
    fields.phone.value = ''
    fields.note.value = ''
    const appointment = slotText(saved)
    announce('Đặt lịch thành công. ' + saved.student + ' · ' + appointment)
    get('sale-success-student').textContent = saved.student
    get('sale-success-slot').textContent = appointment
    saleSuccess.showModal()
  } catch (error) {
    if (revision !== sessionRevision) return
    if (error.code === 'slot_started') window.alert(error.message)
    else announce(error.message, true)
  } finally {
    if (revision === sessionRevision) await loadBookings()
    submit.disabled = false
  }
})
saleSuccess.addEventListener('close', () => {
  if (role === 'sale') fields.student.focus({preventScroll: true})
})

saleCancelReason.addEventListener('input', () => saleCancelReason.setCustomValidity(''))
saleCancelBack.addEventListener('click', () => saleCancel.close())
saleCancel.addEventListener('cancel', event => {
  if (saleCancelConfirm.disabled) event.preventDefault()
})
saleCancelForm.addEventListener('submit', async event => {
  event.preventDefault()
  if (role !== 'sale' || !saleCancellation || saleCancelConfirm.disabled) return
  const cancelReason = saleCancelReason.value.trim()
  saleCancelReason.setCustomValidity(cancelReason ? '' : 'Vui lòng nhập lý do hủy.')
  if (!saleCancelForm.reportValidity()) return

  const revision = sessionRevision
  const {id, student} = saleCancellation
  const errorMessage = get('sale-cancel-error')
  errorMessage.textContent = ''
  saleCancelReason.readOnly = true
  saleCancelBack.disabled = true
  saleCancelConfirm.disabled = true
  saleCancelConfirm.textContent = 'Đang hủy…'
  try {
    const saved = await api('bookings/cancel', {id, cancelReason})
    if (revision !== sessionRevision) return
    saleCancellation = null
    saleCancel.close()
    bookings = bookings.map(booking => booking.id === id ? saved : booking)
    refresh()
    get('sale-history-message').textContent = 'Đã hủy lịch phỏng vấn của ' + student + '.'
    await loadBookings()
    if (revision === sessionRevision) get('sale-history-toggle-' + id)?.focus({preventScroll: true})
  } catch (error) {
    if (revision === sessionRevision) errorMessage.textContent = error.message
  } finally {
    if (revision === sessionRevision) {
      saleCancelReason.readOnly = false
      saleCancelBack.disabled = false
      saleCancelConfirm.disabled = false
      saleCancelConfirm.textContent = 'Xác nhận hủy'
    }
  }
})

const login = get('login')
login.addEventListener('change', (event) => {
  if (event.target.name === 'role') get('login-message').textContent = ''
})
login.addEventListener('submit', async (event) => {
  event.preventDefault()
  const submit = login.querySelector('[type=submit]')
  const message = get('login-message')
  message.classList.add('error')
  message.textContent = ''
  submit.disabled = true
  try {
    const session = await api('login', {code: login.elements.code.value, role: login.elements.role.value})
    login.reset()
    showRole(session.role)
    await loadBookings()
  } catch (error) {
    message.textContent = error.message
  } finally {
    submit.disabled = false
  }
})

async function logout() {
  const activeRole = role
  try {
    await api('logout', {})
    showRole(null)
    login.elements.code.focus()
  } catch (error) {
    const message = get({sale: 'message', operations: 'operations-account-message', teacher: 'teacher-message'}[activeRole])
    message.classList.add('error')
    message.textContent = error.message
  }
}
get('logout').addEventListener('click', logout)

window.addEventListener('hashchange', renderView)
window.addEventListener('focus', () => {
  if (role === 'teacher') refreshTeacherBookings()
  else if (role !== 'operations' || !operationsEditing()) loadBookings()
  loadCapacity()
})
get('operations-export').addEventListener('click', async () => {
  const button = get('operations-export')
  if (role !== 'operations' || button.disabled) return
  const request = Symbol()
  operationsExportRequest = request
  button.disabled = true
  button.setAttribute('aria-busy', 'true')
  get('operations-export-label').textContent = 'Đang xuất…'
  const message = get('operations-message')
  try {
    const response = await api('operations/bookings/export', {
      query: get('operations-search').value.trim(),
      status: get('status-filter').value,
    }, true)
    const workbook = await response.blob()
    if (operationsExportRequest !== request) return
    const url = URL.createObjectURL(workbook)
    const link = document.createElement('a')
    link.href = url
    link.download = response.headers.get('Content-Disposition')?.match(/filename="([^"]+)"/)?.[1]
      ?? 'danh-sach-phong-van.xlsx'
    document.body.append(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (error) {
    if (operationsExportRequest !== request) return
    message.textContent = error.message
    message.classList.add('error')
  } finally {
    if (operationsExportRequest === request) {
      operationsExportRequest = null
      button.disabled = !get('operations-records').querySelector('.operations-record')
      button.removeAttribute('aria-busy')
      get('operations-export-label').textContent = 'Xuất Excel'
    }
  }
})
get('status-filter').addEventListener('change', refresh)
get('operations-search').addEventListener('input', refresh)
get('teacher-search').addEventListener('input', filterTeacherCases)
get('teacher-filter').addEventListener('change', filterTeacherCases)
get('teacher-refresh').addEventListener('click', async () => {
  if (role !== 'teacher' || teacherSaving()) return
  const button = get('teacher-refresh')
  const revision = sessionRevision
  get('teacher-message').textContent = ''
  button.disabled = true
  await loadBookings()
  if (revision === sessionRevision) button.disabled = false
})
get('capacity-day').addEventListener('change', renderCapacity)
get('capacity-refresh').addEventListener('click', loadCapacity)
setInterval(() => {
  if (document.hidden) return
  if (role === 'sale' || (role === 'operations' && !get('operations-bookings').hidden)) loadBookings(true)
  loadCapacity()
}, 30000)
api('session').then(session => {
  showRole(session.role)
  return loadBookings()
}).catch(() => {
  get('login-message').textContent = 'Không thể kết nối máy chủ local.'
})
