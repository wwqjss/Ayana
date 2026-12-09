# 目标机接入：node_exporter 三种部署方式

Ayana 是无 Agent 架构：**目标机器上不安装 Ayana、不配置 SSH、不开放管理端口**。
资源状态（CPU / 内存 / 磁盘 / 网络 / 负载）的数据来自 Prometheus 抓取 node_exporter 的
`node_*` 系列指标。因此接入一台目标机只需两步：

1. 在目标机上运行 node_exporter，并把 **9100 端口只对监控机开放**；
2. 在 Ayana 里登记主机并添加采集目标（见文末「在 Ayana 登记」）。

下面三种部署方式（单机二进制 / Docker·Podman / Kubernetes DaemonSet）任选其一即可，
效果完全相同。下文以 `node_exporter` 默认端口 `9100` 为例，镜像与下载地址中的
`<镜像仓库>`、`<监控机IP>` 请按所在环境替换。

---

## 通用：防火墙与验证

无论哪种方式，目标机都建议**只允许监控机访问 9100**（firewalld 示例）：

```bash
firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=<监控机IP>/32 port port=9100 protocol=tcp accept'
firewall-cmd --reload
```

部署完成后在**目标机本机**验证：

```bash
curl -s http://127.0.0.1:9100/metrics | head -5
```

能输出 `# HELP node_...` 开头的指标即为成功。再从**监控机**验证连通：

```bash
curl -s --max-time 3 http://<目标机IP>:9100/metrics | head -5
```

---

## 方式一：单机（二进制 + systemd）

适合虚机 / 物理机，不依赖容器运行时。

1. 获取 node_exporter 二进制（官方 Release 或内网制品库），放入固定位置：

```bash
install -m 0755 node_exporter /usr/local/bin/node_exporter
```

2. 创建专用系统用户并写入 systemd 单元：

```bash
useradd --system --no-create-home --shell /usr/sbin/nologin node_exporter
```

`/etc/systemd/system/node_exporter.service`：

```ini
[Unit]
Description=Prometheus Node Exporter
After=network-online.target
Wants=network-online.target

[Service]
User=node_exporter
Group=node_exporter
Type=simple
ExecStart=/usr/local/bin/node_exporter \
  --collector.filesystem.mount-points-exclude=^/(dev|proc|sys|run|var/lib/.+)($|/)
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
ProtectSystem=full
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

3. 启动并设置开机自启：

```bash
systemctl daemon-reload
systemctl enable --now node_exporter
systemctl status node_exporter --no-pager
```

---

## 方式二：Docker / Podman 容器

适合已有容器运行时的主机。Docker 与 Podman 命令同理（`docker` 换成 `podman` 即可）。

```bash
docker run -d --name node-exporter --restart=always \
  --net=host --pid=host \
  -v /:/host:ro,rslave \
  <镜像仓库>/prom/node-exporter:latest \
  --path.rootfs=/host
```

说明：

- `--net=host`：9100 直接落在主机 IP 上，Prometheus 按 `目标机IP:9100` 抓取；
- `--pid=host` + `-v /:/host:ro,rslave` + `--path.rootfs=/host`：看到的是**宿主机**的
  进程与文件系统，而不是容器自身的；
- 内网环境把 `<镜像仓库>` 换成内部镜像库前缀（如短链代理）。

验证容器状态：

```bash
docker ps --filter name=node-exporter
curl -s http://127.0.0.1:9100/metrics | head -5
```

---

## 方式三：Kubernetes（DaemonSet，一次覆盖全部节点）

适合 K8s 集群节点（含控制节点）。一个 DaemonSet 即可让**每个节点**都跑起 node_exporter，
随 kubelet 自愈，节点重启无需人工干预。

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: monitoring
---
apiVersion: apps/v1
kind: DaemonSet
metadata:
  name: node-exporter
  namespace: monitoring
spec:
  selector:
    matchLabels: { app: node-exporter }
  template:
    metadata:
      labels: { app: node-exporter }
    spec:
      hostNetwork: true
      hostPID: true
      tolerations:
        - operator: Exists      # 控制节点的 NoSchedule 污点也要跑
      containers:
        - name: node-exporter
          image: <镜像仓库>/prom/node-exporter:latest
          args:
            - --path.procfs=/host/proc
            - --path.sysfs=/host/sys
            - --path.rootfs=/host/root
            - --collector.filesystem.mount-points-exclude=^/(dev|proc|sys|run|var/lib/.+)($|/)
          ports:
            - containerPort: 9100
              hostPort: 9100
          volumeMounts:
            - { name: proc, mountPath: /host/proc, readOnly: true }
            - { name: sys, mountPath: /host/sys, readOnly: true }
            - { name: root, mountPath: /host/root, readOnly: true, mountPropagation: HostToContainer }
      volumes:
        - { name: proc, hostPath: { path: /proc } }
        - { name: sys, hostPath: { path: /sys } }
        - { name: root, hostPath: { path: / } }
```

```bash
kubectl apply -f node-exporter.yaml
kubectl -n monitoring rollout status ds/node-exporter
kubectl -n monitoring get pods -o wide
```

要点：

- `hostNetwork: true`：9100 直接监听在节点 IP 上，Prometheus 抓 `节点IP:9100`；
- `tolerations: [operator: Exists]`：**不能省**——控制节点通常带
  `control-plane:NoSchedule` 污点，不加容忍就只有工作节点有数据；
- `hostPID` + 三个 hostPath 挂载 + `--path.*` 参数：指标反映宿主机而不是容器；
- 若只想纳管部分节点，加 `nodeSelector` 收窄即可。

---

## 在 Ayana 登记（三种方式统一收尾）

1. **资源 → 连接 → 添加主机**：填主机 ID（建议用主机名）、名称、监控地址（目标机 IP）。
2. **资源 → 高级：Prometheus →「正在监控」→ 添加**：地址填 `目标机IP:9100`，
   **资产 id 填第 1 步的主机 ID**——这一步会打上 `asset` 标签，指标才会归到这台机器名下。
3. 约 30 秒（抓取间隔）后，「资源状态」页出现 CPU / 内存 / 磁盘 / 网络 / 负载数据。

---

## 可选：业务检查（HTTP / MySQL）

- **HTTP / 端口探测**（`probe_success` 指标）：目标机**无需安装任何东西**。
  在监控侧部署 blackbox exporter，再于「资源 → 高级：Prometheus」添加探测目标即可。
- **MySQL 状态**（`mysql_up` / 复制状态）：在 MySQL 所在主机部署 mysqld_exporter
  并放行其端口，同样登记为采集目标。

告警、通知、恢复证据全部在服务端闭环，目标机无感知。

---

## 排错速查

| 现象 | 排查方向 |
| --- | --- |
| 本机 `curl :9100/metrics` 有数据，Ayana 无数据 | 防火墙是否只放行了监控机；Prometheus「正在监控」是否添加了 `IP:9100` 且资产 id 与主机 ID 一致（`asset` 标签） |
| 资源状态显示「监控未接入」 | 采集目标未添加，或 `asset` 标签没有对上这台资产 |
| 显示「采集故障」（node_exporter_down） | exporter 进程挂了或端口不通；先看 `systemctl status node_exporter` / `docker ps` / `kubectl -n monitoring get pods` |
| K8s 只有工作节点有数据 | DaemonSet 缺 `tolerations`，控制节点没调度上去 |
| 容器方式指标像「容器自己」 | 缺 `--net=host --pid=host` 或 `--path.rootfs` 挂载参数 |
| 磁盘指标里混进 overlay/tmpfs | `--collector.filesystem.mount-points-exclude` 参数缺失 |

相关阅读：[配置说明](CONFIGURATION.md)（required_checks 等服务端配置）、
[运维手册](OPERATIONS.md)（备份与故障排查）。
