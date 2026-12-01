// pm2 config for the read-only recorder + POLY//LAB dashboard.
//
//   pm2 start ecosystem.config.js     # start
//   pm2 logs poly-lab                 # live logs
//   pm2 monit                         # terminal monitor (CPU, memory, logs)
//   pm2 restart poly-lab              # after `git pull && cargo build --release`
//   pm2 save && pm2 startup           # start again automatically after a VPS reboot
//
// Settings live in .env next to this file (not tracked by git, so `git pull` never conflicts):
//   WEB_PASSWORD=...        dashboard password (required to open it on the VPS IP)
//   ASSETS=btc,eth,sol      which coins          (default btc,eth,sol)
//   INTERVALS=5m            5m, 15m, 1h, ...     (default 5m)
//   RECORD_DIR=data         where recordings go  (default data)
//   WEB_PORT=8080 / WEB_USER=admin
// This process has no wallet and cannot place orders.
module.exports = {
  apps: [
    {
      name: "poly-lab",
      cwd: __dirname,
      script: "./target/release/polymarket-arb",
      args: "--record",
      interpreter: "none", // native binary, not a Node script
      autorestart: true,
      restart_delay: 5000,
      max_restarts: 1000,
      kill_timeout: 5000,
      max_memory_restart: "800M", // the in-process backtest can use RAM on small VPSes
      time: true, // timestamp each log line
      env: {
        RUST_LOG: "info,polymarket_client_sdk_v2=warn",
      },
    },
  ],
};
