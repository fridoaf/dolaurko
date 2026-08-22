const widths = [320, 375, 414, 768]
const pages = await fetch('http://127.0.0.1:9223/json').then((response) => response.json())
const target = pages.find((item) => item.type === 'page')
if (!target) throw new Error('Chrome CDP page target not found')

const socket = new WebSocket(target.webSocketDebuggerUrl)
await new Promise((resolve, reject) => {
  socket.addEventListener('open', resolve, { once: true })
  socket.addEventListener('error', reject, { once: true })
})

let requestId = 0
const pending = new Map()
socket.addEventListener('message', (event) => {
  const message = JSON.parse(event.data)
  if (!message.id || !pending.has(message.id)) return
  const { resolve, reject } = pending.get(message.id)
  pending.delete(message.id)
  if (message.error) reject(new Error(message.error.message))
  else resolve(message.result)
})

function send(method, params = {}) {
  const id = ++requestId
  socket.send(JSON.stringify({ id, method, params }))
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }))
}

for (const width of widths) {
  await send('Emulation.setDeviceMetricsOverride', {
    width,
    height: 1200,
    deviceScaleFactor: 1,
    mobile: true,
    screenWidth: width,
    screenHeight: 1200,
  })
  await send('Page.reload', { ignoreCache: true })
  await new Promise((resolve) => setTimeout(resolve, 900))
  const evaluation = await send('Runtime.evaluate', {
    returnByValue: true,
    expression: `(() => {
      const interactive = [...document.querySelectorAll('button:not([hidden]), input:not([type="hidden"]), select, [tabindex="0"]')]
        .filter((element) => getComputedStyle(element).display !== 'none' && element.getClientRects().length)
      const tooSmall = interactive
        .filter((element) => {
          if (['checkbox', 'radio'].includes(element.type)) return (element.closest('label')?.getBoundingClientRect().height || 0) < 44
          return element.getBoundingClientRect().height < 44
        })
        .map((element) => ({ name: element.getAttribute('aria-label') || element.innerText || element.name, height: element.getBoundingClientRect().height }))
      const wrapped = [...document.querySelectorAll('button')]
        .filter((element) => element.getClientRects().length && element.scrollHeight > element.clientHeight + 1)
        .map((element) => element.innerText.trim())
      return {
        width: innerWidth,
        clientWidth: document.documentElement.clientWidth,
        scrollWidth: document.documentElement.scrollWidth,
        bodyScrollWidth: document.body.scrollWidth,
        tooSmall,
        wrapped,
      }
    })()`
  })
  console.log(JSON.stringify(evaluation.result.value))
}

socket.close()
