import * as THREE from 'three';
import { createLevel } from './level.js';
import { Player } from './player.js';
import { EnemyManager } from './enemies.js';
import { Hud } from './hud.js';

// --- Renderer / scene / camera ---
const canvas = document.getElementById('scene');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(
  75,
  window.innerWidth / window.innerHeight,
  0.1,
  400
);

window.addEventListener('resize', () => {
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
});

// --- Game objects ---
const level = createLevel(scene);
const hud = new Hud();
const player = new Player(camera, canvas, level.colliders);
const enemies = new EnemyManager(scene, level.colliders);
const raycaster = new THREE.Raycaster();

let score = 0;
let running = false; // true while playing (pointer locked)

// --- Wiring ---
player.onDamage = (amount) => {
  hud.setHealth(player.health);
  hud.flashDamage();
  if (!player.alive) gameOver();
};

player.onShoot = (hitEnemy, point) => {
  spawnTracer(point);
  if (hitEnemy) {
    hud.showHitmarker();
    const killed = hitEnemy.damage(15);
    if (killed) {
      score += 100;
      hud.setScore(score);
    }
  }
};

player.onAmmoChange = (ammo, reserve) => hud.setAmmo(ammo, reserve);

enemies.onPlayerHit = (amount) => player.damage(amount);
enemies.onWaveStart = (wave) => {
  hud.setWave(wave);
  hud.showWaveBanner(wave);
};

// --- Tracer effect ---
const tracers = [];
function spawnTracer(point) {
  const from = camera.position
    .clone()
    .add(
      new THREE.Vector3(0.25, -0.2, -0.6).applyQuaternion(camera.quaternion)
    );
  const geo = new THREE.BufferGeometry().setFromPoints([from, point]);
  const line = new THREE.Line(
    geo,
    new THREE.LineBasicMaterial({ color: 0xffd97a, transparent: true, opacity: 0.9 })
  );
  scene.add(line);
  tracers.push({ line, life: 0.08 });
}

function updateTracers(dt) {
  for (let i = tracers.length - 1; i >= 0; i--) {
    const t = tracers[i];
    t.life -= dt;
    if (t.life <= 0) {
      scene.remove(t.line);
      t.line.geometry.dispose();
      t.line.material.dispose();
      tracers.splice(i, 1);
    }
  }
}

// --- Pointer lock / game state ---
function startGame() {
  canvas.requestPointerLock();
}

document.addEventListener('pointerlockchange', () => {
  const locked = document.pointerLockElement === canvas;
  if (locked) {
    running = true;
    hud.hideOverlays();
  } else if (player.alive) {
    // Paused: show start screen again to re-lock.
    running = false;
    hud.showStart();
  }
});

document.getElementById('startScreen').addEventListener('click', startGame);

function gameOver() {
  running = false;
  document.exitPointerLock();
  hud.showGameOver(score, enemies.wave);
}

document.getElementById('restartBtn').addEventListener('click', () => {
  player.reset();
  enemies.reset();
  score = 0;
  hud.setScore(0);
  hud.setWave(1);
  hud.setHealth(100);
  hud.setAmmo(player.ammo, player.reserve);
  hud.setReloading(false);
  canvas.requestPointerLock();
});

// --- Main loop ---
const clock = new THREE.Clock();

function animate() {
  requestAnimationFrame(animate);
  const dt = Math.min(clock.getDelta(), 0.1);

  if (running) {
    player.update(dt, raycaster, enemies.meshes);
    enemies.update(dt, player.position);
    hud.setReloading(player.reloading);
  }
  updateTracers(dt);

  renderer.render(scene, camera);
}

// Initial HUD state.
hud.setHealth(100);
hud.setAmmo(player.ammo, player.reserve);
hud.setScore(0);
hud.setWave(1);
hud.showStart();

animate();
