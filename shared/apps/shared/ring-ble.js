// Ring accelerometer + touch over Web Bluetooth, for the plain HTML apps (ES module).
// Same behavior as the Vite apps' src/lib/shared/accelerometer/ble.ts (keep them in step):
// retries, a status callback, a disconnect handler, and the polling fallback for Chrome on
// Linux (no notifications after the first connection in a page).
// Needs ../shared/last-ring.js loaded first (plain <script>): automatic connection.
//
//   import * as ring from '../shared/ring-ble.js';
//   ring.setNtfHandler(({x, y, z}) => ...);   // g, ~11 samples/s
//   ring.setBtnHandler((pressed) => ...);     // 1 / 0
//   await ring.connectToBLE((status) => ...); // throws a message for the user
//   ring.autoConnect(connectButton);          // the last ring, on page load

const lastRing = globalThis.libringLastRing; // ../shared/last-ring.js

const serviceUuid = '00112233-4455-6677-8899-aabbccddeeff';
const accelCharacteristicUuid = 'f2909165-4ce5-8da2-4c10-8b38c19f65cc';
const btnCharacteristicUuid = '368d553d-154a-1aa8-3f46-2e87b5e5cd54';

const ATTEMPTS = 3;
const CONNECT_TIMEOUT_MS = 10000; // a connection that isn't up by then rarely comes up
const DATA_TIMEOUT_MS = 4000; // the ring streams ~11 samples/s as soon as subscribed
const NOTIFY_WAIT_MS = 1500; // no notification by then: poll instead (see startPolling)

let device = null;
let pendingDevice = null; // ring for the next connectToBLE() (automatic connection)
let accelCharacteristic = null;
let btnCharacteristic = null;
let accelNtfHandler = () => {};
let btnNtfHandler = () => {};
let disconnectHandler = () => {};
let userDisconnect = false;
let lastAccelTime = 0;
let polling = false;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function withTimeout(promise, ms, what) {
    return new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error(`${what}: no answer after ${ms / 1000} s`)), ms);
        promise.then(
            (v) => { clearTimeout(timer); resolve(v); },
            (e) => { clearTimeout(timer); reject(e); },
        );
    });
}

// Byte 6: the range the ring reports (0: +-2 g ... 3: +-16 g); older firmware: none (+-2 g)
const coordValToG = (coord, sens) => [1, 2, 4, 8][Math.min(sens, 3)] * 0.001 * coord;

function handleAccelNotification(event) {
    try {
        const value = event.target.value;
        const sens = value.byteLength > 6 ? value.getUint8(6) : 0;
        const x = coordValToG(value.getInt16(0, false) >> 4, sens);
        const y = coordValToG(value.getInt16(2, false) >> 4, sens);
        const z = coordValToG(value.getInt16(4, false) >> 4, sens);
        lastAccelTime = Date.now();
        accelNtfHandler({ x, y, z, timestamp: new Date().toLocaleTimeString() });
    } catch (error) {
        console.error('Error processing accelerometer notification:', error);
    }
}

function handleButtonNotification(event) {
    btnNtfHandler(event.target.value.getInt8(0));
}

// Chrome on Linux (BlueZ) only delivers notifications in the first connection after the
// page loads. Reading the values still works: accelerometer in a loop (~11 reads/s, the
// ring's rate), button every 4th read.
async function startPolling() {
    polling = true;
    console.log('No notifications (Chrome reconnection issue): reading the values instead');
    let lastButton = null;
    for (let i = 0; polling && device?.gatt?.connected; i++) {
        try {
            const value = await accelCharacteristic.readValue();
            handleAccelNotification({ target: { value } });
            if (i % 4 === 0) {
                const b = await btnCharacteristic.readValue();
                const pressed = b.getInt8(0);
                if (lastButton !== null && pressed !== lastButton) handleButtonNotification({ target: { value: b } });
                lastButton = pressed;
            }
        } catch (error) {
            if (!device?.gatt?.connected) break;
            console.warn('Read failed:', error);
            await sleep(200);
        }
    }
    polling = false;
}

// One connection attempt: GATT connection, characteristics, notifications, first data
async function connectOnce() {
    const server = await withTimeout(lastRing.gattConnect(device), CONNECT_TIMEOUT_MS, 'Connection');
    const service = await server.getPrimaryService(serviceUuid);
    accelCharacteristic = await service.getCharacteristic(accelCharacteristicUuid);
    btnCharacteristic = await service.getCharacteristic(btnCharacteristicUuid);

    accelCharacteristic.removeEventListener('characteristicvaluechanged', handleAccelNotification);
    accelCharacteristic.addEventListener('characteristicvaluechanged', handleAccelNotification);
    btnCharacteristic.removeEventListener('characteristicvaluechanged', handleButtonNotification);
    btnCharacteristic.addEventListener('characteristicvaluechanged', handleButtonNotification);

    lastAccelTime = 0;
    polling = false;
    const subscribed = Date.now();
    await accelCharacteristic.startNotifications();
    await btnCharacteristic.startNotifications();

    while (!lastAccelTime) {
        const waited = Date.now() - subscribed;
        if (waited > DATA_TIMEOUT_MS) throw new Error('Connected, but no accelerometer data');
        if (waited > NOTIFY_WAIT_MS && !polling) startPolling(); // runs until disconnection
        await sleep(100);
    }
    console.log(`First accelerometer data ${lastAccelTime - subscribed} ms after subscribing`);
}

/**
 * Choose a ring (browser dialog) and connect, retrying up to ATTEMPTS times. onStatus gets
 * progress messages. Throws (with a message for the user) if all attempts fail.
 */
export async function connectToBLE(onStatus = () => {}) {
    if (!navigator.bluetooth) {
        throw new Error('Web Bluetooth is not available in this browser: use Chrome or Edge (iPhone / iPad: the Bluefy app)');
    }
    if (pendingDevice) { // the last ring (autoConnect()): no chooser
        device = pendingDevice;
        pendingDevice = null;
    } else {
        device = await navigator.bluetooth.requestDevice({
            filters: [{ namePrefix: 'LibRing' }, { name: 'TEST' }], // LibRing_SR08_XXX...; LibRing_XX, LibRing, TEST: older firmware
            optionalServices: [serviceUuid],
        });
    }
    if (!device.gatt) throw new Error('No GATT Server');
    device.removeEventListener('gattserverdisconnected', onDisconnected);
    device.addEventListener('gattserverdisconnected', onDisconnected);

    let lastError = null;
    for (let attempt = 1; attempt <= ATTEMPTS; attempt++) {
        onStatus(attempt === 1 ? 'Connecting…' : `Connecting… (attempt ${attempt}/${ATTEMPTS})`);
        try {
            userDisconnect = true; // a failed attempt's disconnection isn't a ring drop
            await connectOnce();
            userDisconnect = false;
            onStatus('Connected');
            lastRing.remember(device);
            return device;
        } catch (error) {
            lastError = error;
            console.warn(`Connection attempt ${attempt}/${ATTEMPTS} failed:`, error);
            device.gatt.disconnect(); // also aborts a connection still pending
            await sleep(500);
        }
    }
    userDisconnect = false;
    const reason = lastError instanceof Error ? lastError.message : String(lastError);
    throw new Error(
        `Could not connect to ${device.name || 'the ring'} (${reason}). ` +
            'Check that it is charged, close by, and not connected to another app or tab, then try again.',
    );
}

/** On page load: connect to the last ring if the browser still allows it, by clicking the
 *  app's Connect button (its usual path, without the chooser). */
export function autoConnect(connectButton) {
    if (!connectButton || !navigator.bluetooth) return;
    lastRing.autoConnect((d) => {
        pendingDevice = d;
        connectButton.click();
    });
}

// Leaving or reloading the page: release the ring at once
lastRing.releaseOnLeave(() => {
    if (device?.gatt?.connected) userDisconnect = true; // not a ring drop
    return device;
});

export async function disconnectFromBLE() {
    if (!device?.gatt) return;
    userDisconnect = true;
    if (device.gatt.connected) device.gatt.disconnect();
    else onDisconnected();
}

function onDisconnected() {
    polling = false;
    try {
        accelCharacteristic?.removeEventListener('characteristicvaluechanged', handleAccelNotification);
    } catch (error) { /* gone */ }
    // the ring dropped the connection (not the user, not a failed attempt): tell the page
    if (!userDisconnect) disconnectHandler();
    userDisconnect = false;
}

/** True while reading the values instead of getting notifications (slower touch) */
export function isPolling() { return polling; }

/** Called when the ring drops the connection by itself (out of range, battery, ...) */
export function setDisconnectHandler(handler) { disconnectHandler = handler; }
export function setNtfHandler(handler) { accelNtfHandler = handler; }
export function setBtnHandler(handler) { btnNtfHandler = handler; }
