const $ = (id) => document.getElementById(id);

export class Hud {
  constructor() {
    this.healthFill = $('healthFill');
    this.healthText = $('healthText');
    this.ammoText = $('ammoText');
    this.reloadText = $('reloadText');
    this.scoreText = $('scoreText');
    this.waveText = $('waveText');
    this.hitmarker = $('hitmarker');
    this.vignette = $('damageVignette');
    this.waveBanner = $('waveBanner');
    this.startScreen = $('startScreen');
    this.gameOverScreen = $('gameOverScreen');
    this.finalScore = $('finalScore');
    this.finalWave = $('finalWave');

    this._hitTimer = null;
    this._bannerTimer = null;
  }

  setHealth(hp) {
    const v = Math.max(0, Math.round(hp));
    this.healthFill.style.width = `${v}%`;
    this.healthText.textContent = String(v);
  }

  setAmmo(ammo, reserve) {
    this.ammoText.innerHTML =
      `${ammo} <span class="ammoReserve">/ ${reserve}</span>`;
  }

  setReloading(reloading) {
    this.reloadText.classList.toggle('hidden', !reloading);
  }

  setScore(score) {
    this.scoreText.textContent = String(score);
  }

  setWave(wave) {
    this.waveText.textContent = String(wave);
  }

  showHitmarker() {
    this.hitmarker.classList.remove('hidden');
    clearTimeout(this._hitTimer);
    this._hitTimer = setTimeout(
      () => this.hitmarker.classList.add('hidden'),
      120
    );
  }

  flashDamage() {
    this.vignette.classList.add('flash');
    setTimeout(() => this.vignette.classList.remove('flash'), 90);
  }

  showWaveBanner(wave) {
    this.waveBanner.textContent = `WAVE ${wave} INCOMING`;
    this.waveBanner.classList.remove('hidden');
    clearTimeout(this._bannerTimer);
    this._bannerTimer = setTimeout(
      () => this.waveBanner.classList.add('hidden'),
      2500
    );
  }

  showStart() {
    document.body.dataset.state = 'menu';
    this.startScreen.classList.remove('hidden');
    this.gameOverScreen.classList.add('hidden');
  }

  hideOverlays() {
    document.body.dataset.state = 'playing';
    this.startScreen.classList.add('hidden');
    this.gameOverScreen.classList.add('hidden');
  }

  showGameOver(score, wave) {
    document.body.dataset.state = 'gameover';
    this.finalScore.textContent = String(score);
    this.finalWave.textContent = String(wave);
    this.gameOverScreen.classList.remove('hidden');
  }
}
