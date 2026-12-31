import * as THREE from 'three';
import { sampleGroundHeight, clampToArena } from './level.js';

const EYE_HEIGHT = 1.7;
const WALK_SPEED = 6;
const SPRINT_SPEED = 9.5;
const MAG_SIZE = 30;
const START_RESERVE = 120;
const FIRE_INTERVAL = 0.11; // seconds between auto-fire shots
const RELOAD_TIME = 2.0;

export class Player {
  constructor(camera, domElement, colliders) {
    this.camera = camera;
    this.dom = domElement;
    this.colliders = colliders;

    this.position = new THREE.Vector3(0, EYE_HEIGHT, 0);
    this.yaw = 0;
    this.pitch = 0;

    this.health = 100;
    this.alive = true;

    this.ammo = MAG_SIZE;
    this.reserve = START_RESERVE;
    this.reloading = false;
    this.reloadTimer = 0;
    this.fireCooldown = 0;
    this.triggerHeld = false;

    this.keys = new Set();

    // Callbacks wired by main.js
    this.onDamage = null; // (amount) => {}
    this.onShoot = null; // (hitEnemy|null, point) => {}
    this.onAmmoChange = null;

    this._bindEvents();
  }

  _bindEvents() {
    document.addEventListener('mousemove', (e) => {
      if (document.pointerLockElement !== this.dom) return;
      this.yaw -= e.movementX * 0.0022;
      this.pitch -= e.movementY * 0.0022;
      const lim = Math.PI / 2 - 0.05;
      this.pitch = Math.max(-lim, Math.min(lim, this.pitch));
    });

    document.addEventListener('keydown', (e) => {
      this.keys.add(e.code);
      if (e.code === 'KeyR') this.reload();
    });
    document.addEventListener('keyup', (e) => this.keys.delete(e.code));

    this.dom.addEventListener('mousedown', (e) => {
      if (e.button === 0) this.triggerHeld = true;
    });
    document.addEventListener('mouseup', (e) => {
      if (e.button === 0) this.triggerHeld = false;
    });
  }

  reset() {
    this.position.set(0, EYE_HEIGHT, 0);
    this.yaw = 0;
    this.pitch = 0;
    this.health = 100;
    this.alive = true;
    this.ammo = MAG_SIZE;
    this.reserve = START_RESERVE;
    this.reloading = false;
    this.reloadTimer = 0;
    this.fireCooldown = 0;
    this.triggerHeld = false;
    this.keys.clear();
  }

  reload() {
    if (this.reloading || this.ammo >= MAG_SIZE || this.reserve <= 0) return;
    this.reloading = true;
    this.reloadTimer = RELOAD_TIME;
  }

  damage(amount) {
    if (!this.alive) return;
    this.health -= amount;
    if (this.onDamage) this.onDamage(amount);
    if (this.health <= 0) {
      this.health = 0;
      this.alive = false;
    }
  }

  _tryShoot(raycaster, enemyMeshes) {
    if (this.reloading || this.fireCooldown > 0) return;
    if (this.ammo <= 0) {
      this.reload();
      return;
    }
    this.ammo--;
    this.fireCooldown = FIRE_INTERVAL;
    if (this.onAmmoChange) this.onAmmoChange(this.ammo, this.reserve);

    // Slight spread.
    const spread = 0.012;
    raycaster.set(
      this.camera.position,
      new THREE.Vector3(
        (Math.random() - 0.5) * spread,
        (Math.random() - 0.5) * spread,
        -1
      ).applyQuaternion(this.camera.quaternion).normalize()
    );
    raycaster.far = 200;

    const hits = raycaster.intersectObjects(enemyMeshes, true);
    let hitEnemy = null;
    let point = raycaster.ray.at(100, new THREE.Vector3());
    if (hits.length > 0) {
      point = hits[0].point;
      // Walk up to the enemy root group.
      let obj = hits[0].object;
      while (obj && !obj.userData.enemy) obj = obj.parent;
      if (obj) hitEnemy = obj.userData.enemy;
    }
    if (this.onShoot) this.onShoot(hitEnemy, point);
  }

  update(dt, raycaster, enemyMeshes) {
    if (!this.alive) return;

    // --- Movement ---
    const sprint = this.keys.has('ShiftLeft') || this.keys.has('ShiftRight');
    const speed = sprint ? SPRINT_SPEED : WALK_SPEED;
    const forward = new THREE.Vector3(-Math.sin(this.yaw), 0, -Math.cos(this.yaw));
    const right = new THREE.Vector3(-forward.z, 0, forward.x);

    const move = new THREE.Vector3();
    if (this.keys.has('KeyW')) move.add(forward);
    if (this.keys.has('KeyS')) move.sub(forward);
    if (this.keys.has('KeyD')) move.add(right);
    if (this.keys.has('KeyA')) move.sub(right);
    if (move.lengthSq() > 0) {
      move.normalize().multiplyScalar(speed * dt);
      this.position.x += move.x;
      this.position.z += move.z;
    }

    clampToArena(this.position, this.colliders);
    this.position.y = sampleGroundHeight(this.position.x, this.position.z) + EYE_HEIGHT;

    // --- Camera ---
    this.camera.position.copy(this.position);
    this.camera.rotation.set(0, 0, 0);
    this.camera.rotateY(this.yaw);
    this.camera.rotateX(this.pitch);

    // --- Timers / firing ---
    if (this.fireCooldown > 0) this.fireCooldown -= dt;
    if (this.reloading) {
      this.reloadTimer -= dt;
      if (this.reloadTimer <= 0) {
        const need = MAG_SIZE - this.ammo;
        const take = Math.min(need, this.reserve);
        this.ammo += take;
        this.reserve -= take;
        this.reloading = false;
        if (this.onAmmoChange) this.onAmmoChange(this.ammo, this.reserve);
      }
    } else if (this.triggerHeld) {
      this._tryShoot(raycaster, enemyMeshes);
    }
  }
}
