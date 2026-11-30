# Fórmulas del Proyecto — Trabajo Final Tráfico 2026

Documento de referencia con todas las ecuaciones teóricas, físicas, estadísticas y de simulación implementadas en el repositorio (`analizar.py`, `analizar_t2..5.py`, `analizar_http.py`, `analizar_h1..5.py`, `correr_h2..5.py` y `app/generador.py`).

---

## Nomenclatura de variables

| Símbolo | Significado | Unidades / Valores en el proyecto |
| :---: | :--- | :--- |
| $\eta$ | Eficiencia de encapsulación TCP/IP/Ethernet | $1448 / 1514 \approx 0.956407$ (`ETA`) |
| $\text{MSS}$ | Tamaño máximo de segmento TCP (con *timestamps* de 12 B) | $1448\text{ B}$ ($\text{MTU } 1500 - 20 - 20 - 12$) |
| $C$ | Capacidad del enlace cuello de botella (`tc tbf rate` en `r_bn`) | Mbit/s (o B/s $= C_{\text{Mbit}}\cdot 10^6 / 8$) |
| $\text{BDP}$ | Producto ancho de banda $\times$ retardo ($C \cdot \text{RTT}_0$) | Bytes (p. ej. $250\,000\text{ B}$ a $100\text{ Mbit/s}, 20\text{ ms}$) |
| $B,\ b$ | Tamaño del buffer FIFO drop-tail en `r_bn` y razón $b = B/\text{BDP}$ | Bytes / adimensional |
| $W$ | Parte 1: ventana TCP efectiva/solicitada · Parte 2: *sojourn time* ($W \equiv T$) | Bytes (P1) / s o ms (P2) |
| $\text{RTT}$ | Tiempo de ida y vuelta ($\text{RTT}_0$ base/configurado, $\text{srtt}$ del emisor) | ms o s |
| $p$ | Probabilidad de pérdida de paquetes (`netem loss`) | Fracción en $[0,1]$ (o porcentaje) |
| $x,\ U$ | *Goodput* medido/teórico y utilización del enlace $U = x / (\eta C)$ | Mbit/s / adimensional (%) |
| $\lambda$ | Tasa media de arribos de pedidos HTTP (proceso de Poisson) | req/s |
| $\mu$ | Tasa media de servicio de un servidor ($\mu = 1 / E[S]$) | req/s |
| $\rho$ | Factor de utilización ($\rho_{\text{req}} = \lambda E[S]/K$, $\rho_{\text{cgroup}} = \Delta\text{CPU}/\Delta t$) | Adimensional en $[0, 1)$ |
| $c_s^2,\ c_a^2$ | Coeficientes de variación al cuadrado del servicio y de interllegadas | $\text{Var}(S)/E[S]^2$, $\text{Var}(A)/E[A]^2$ |
| $D,\ s_0,\ s_{\text{ovh}},\ c_0$ | Demanda pura de CPU, costo vacío ($D=0$), *overhead* HTTP ($0.75\text{ ms}$) y latencia externa base ($2.2\text{ ms}$) | s o ms |
| $K$ | Cantidad de servidores backend paralelos detrás de HAProxy | $K = 2$ (`api1`, `api2` en H5) |

---

# Parte 1 — Control de Congestión TCP (T1–T5)

## T1 — Calibración de la emulación (`analizar.py`)

1. **Nombre y objetivo:** *Calibración de la emulación* — Verificar que la topología Docker + `tc` entrega con precisión la capacidad $C$, el retardo $\text{RTT}$, el *jitter* $J$ y la tasa de pérdida $p$ configurados antes de medir fenómenos TCP.

2. **Modelos teóricos y físicos:**
   - **Goodput máximo teórico (eficiencia de trama):**
     $$x_{\max} = \eta \cdot C, \qquad \eta = \frac{\text{MSS}}{\text{Trama Ethernet}} = \frac{1448}{1514} \approx 0.956407$$
     *Significado:* fracción útil de payload TCP que cabe en una trama Ethernet estándar de 1514 B (14 B Ethernet + 20 B IPv4 + 20 B TCP + 12 B opción *timestamps* + 1448 B de datos).
     *Parámetros de Linux que la modifican:* `ethtool -K gro off gso off tso off` (sin desactivar *offloads* el kernel arma supertramas $>1514\text{ B}$), `net.ipv4.tcp_timestamps=1`, `tc tbf rate/burst/limit` en `r_bn`, y en BBR las fases periódicas `ProbeRTT` reducen levemente $x$ por debajo de $\eta C$.
   - **Composición de retardo y *jitter* normal bilateral:**
     $$\mu_{\text{RTT}} = \text{RTT}_{\text{cfg}} + \text{RTT}_{\text{base}}, \qquad \sigma_{\text{RTT}} = \sqrt{2}\,J$$
     *Significado:* `config/tc.sh` aplica `netem delay (RTT/2)ms Jms distribution normal` de manera independiente en ambos sentidos de `r_wan`; la suma de dos variables independientes $\mathcal{N}(\text{RTT}/2, J^2)$ produce media $\text{RTT}$ y desvío estándar $\sqrt{J^2 + J^2} = \sqrt{2}\,J$.
     *Parámetros de Linux:* `tc netem` (`limit 100000` para evitar descartes propios), precisión de temporizadores `hrtimers` del kernel y aislamiento `cpuset`.
   - **Pérdida independiente (modelo Bernoulli / Binomial):**
     $$X_i \sim \text{Bin}(m, p) \implies \frac{\text{Var}(X_i)}{E[X_i]} = 1 - p$$
     *Significado:* si las pérdidas por paquete son independientes sin ráfagas, el conteo de paquetes perdidos por intervalo de 1 s sigue una binomial cuyo índice de dispersión es $1 - p$.
     *Parámetros de Linux:* `tc netem loss p%` solo en la interfaz de salida `srv -> cli` de `r_wan` con `limit 100000` (un `limit` chico introduciría pérdidas en ráfaga por cola).

3. **Fórmulas estadísticas y de validación (`analizar.py`):**
   - **Descarte de transitorio en `iperf3 -R`:** se filtran los intervalos `omitted` de `-O` y se descarta siempre el primer intervalo efectivo (`trimmed = valid_intervals[1:]`) por incluir datos en vuelo.
   - **IC 95 % $t$ de Student entre repeticiones independientes (`t_ci_95`):**
     $$\bar{x} \pm t_{0.975,\, n-1}\frac{s}{\sqrt{n}}, \qquad s = \sqrt{\frac{1}{n-1}\sum_{i=1}^{n}(x_i - \bar{x})^2}$$
   - **Error relativo y prueba $t$ de una muestra (`stats.ttest_1samp`):**
     $$\text{Error}(\%) = 100\cdot\frac{\bar{x} - \eta C}{\eta C}, \qquad t = \frac{\bar{x} - \eta C}{s / \sqrt{n}}$$
   - **Autocorrelación de lag 1 entre intervalos consecutivos de 1 s (`lag1_autocorr`):**
     $$r_1 = \frac{\sum_{t=1}^{m-1}(y_t - \bar{y})(y_{t+1} - \bar{y})}{\sqrt{\sum_{t=1}^{m-1}(y_t - \bar{y})^2 \sum_{t=1}^{m-1}(y_{t+1} - \bar{y})^2}}$$
   - **ANOVA de dos factores (`C × algoritmo` sobre $x/(\eta C)$) y diagnóstico de supuestos:**
     modelo lineal `ratio_etaC ~ C(C_mbit) * C(alg)` con tabla ANOVA Tipo II (`anova_lm(..., typ=2)`), normalidad de residuos con **Shapiro-Wilk** ($W$), homocedasticidad con **Levene** ($F$) y respaldo no paramétrico entre algoritmos con **Kruskal-Wallis** ($H$).
   - **Prueba de Kolmogorov-Smirnov de forma contra la normal teórica fija (evita sesgo de Lilliefors):**
     $$D_N = \sup_{y}\left|F_N(y) - \Phi\!\left(\frac{y - (\text{RTT}_{\text{base}} + 50)}{\sqrt{2}\,J}\right)\right|$$
   - **IC exacto de Clopper-Pearson (95 %) para la proporción de pérdida $k/n$ (`clopper_pearson_ci`):**
     $$p_{\text{lo}} = \text{Beta}^{-1}\!\left(\frac{\alpha}{2};\, k,\, n - k + 1\right), \qquad p_{\text{hi}} = \text{Beta}^{-1}\!\left(1 - \frac{\alpha}{2};\, k + 1,\, n - k\right)$$
   - **Prueba $\chi^2$ de homogeneidad entre repeticiones e índice de dispersión por intervalo:**
     $$\chi^2 = \sum_{r,j}\frac{(O_{rj} - E_{rj})^2}{E_{rj}}, \qquad D_{\text{disp}} = \frac{s^2_{\text{lost}}}{\bar{x}_{\text{lost}}}$$

---

## T2 — Ventana y BDP (`analizar_t2.py`)

1. **Nombre y objetivo:** *Ventana y BDP* — Verificar la relación $x = \min(\eta C, W/\text{RTT})$ en ventana fija y medir la utilización y formación de cola de Reno, Cubic y BBR con ventana libre y $B = \text{BDP}$.

2. **Modelos teóricos y físicos:**
   - **Límite por ventana (Ley de Little en bytes en vuelo) y BDP:**
     $$x = \min\!\left(\eta C,\ \frac{W}{\text{RTT}}\right), \qquad \text{BDP} = \frac{C_{\text{bit/s}}}{8}\cdot \text{RTT}_0$$
     *Significado:* un emisor no puede sostener más de $W$ bytes en vuelo por cada $\text{RTT}$; cuando $W < \text{BDP}$ manda la ventana y el algoritmo de congestión es irrelevante; cuando $W \ge \text{BDP}$ satura en $\eta C$.
     *Parámetros de Linux:* `net.core.rmem_max`, `net.core.wmem_max`, `net.ipv4.tcp_rmem`, `net.ipv4.tcp_wmem` (elevados a 4 MB para no recortar `-w 512K`/`1024K`), reserva interna de `sk_buff` en Linux (duplica y descuenta *overhead* del buffer de socket, haciendo que `snd_wnd` efectivo difiera del `-w` pedido) y *auto-tuning* TCP (`tcp_moderate_rcvbuf`) en ventana libre.
   - **Utilización y ocupación relativa de cola en ventana libre ($B = \text{BDP}$):**
     $$U(\%) = 100\cdot\frac{x}{\eta C}, \qquad \frac{\bar{q}}{\text{BDP}}$$
     *Significado:* los algoritmos basados en pérdida (Reno, Cubic) llenan el buffer hasta provocar descarte ($\bar{q}/\text{BDP}$ alto), mientras BBR busca operar cerca de $\text{BDP}$ con menor cola media.

3. **Fórmulas estadísticas y de validación (`analizar_t2.py`):**
   - **Extracción desde el emisor real (`extract_iperf_tcp`):** lee `server_output_json` (`iperf3 -s -J` + `--get-server-output`) para obtener `srtt` medio (µs $\to$ ms), `snd_wnd` medio (ventana efectiva en bytes) y `rcvbuf_actual`.
   - **Regresión lineal log-log estrictamente en la región limitada por ventana ($W/\text{RTT} < 0.85\,\eta C$):**
     $$\log_{10}(x) = \beta_1 \log_{10}\!\left(\frac{W}{\text{RTT}}\right) + \beta_0, \qquad \text{IC 95\%}(\beta_1) = \hat{\beta}_1 \pm t_{0.975,\,n-2}\,\text{SE}(\hat{\beta}_1)$$
     calculada en paralelo con $(W_{\text{req}}, \text{RTT}_{\text{cfg}})$ y con $(W_{\text{eff}}, \text{srtt})$ para comparar cuál explica mejor (pendiente teórica $\beta_1 = 1$, coeficiente $R^2$).
   - **Estadística de cola (`extract_queue_stats`):** media y percentil 95 de `backlog` del `tbf` en `cola.jsonl` descartando los primeros `omit_s + 1` s, más IC 95 % $t$ de Student entre repeticiones en serie `libre`.

---

## T3 — Tamaño del buffer (`analizar_t3.py`)

1. **Nombre y objetivo:** *Tamaño del buffer* — Evaluar la utilización y cola media frente a $b = B/\text{BDP}$ para 1 flujo (Reno, Cubic, BBR) y comprobar la regla $B = \text{BDP}/\sqrt{N}$ y la sincronización con $N \in \{4, 16\}$ flujos Reno.

2. **Modelos teóricos y físicos:**
   - **Diente de sierra de Reno (1 flujo, AIMD $+1\text{ MSS}/\text{RTT}$ y retroceso $\beta = 0.5$):**
     $$U_{\text{Reno}}(b) = \begin{cases} \dfrac{3}{4}\,\dfrac{(1+b)^2}{1+b+b^2}, & b < 1 \\[8pt] 1, & b \ge 1 \end{cases}$$
     *Significado:* si $B \ge \text{BDP}$ ($b \ge 1$), al reducir la ventana a la mitad desde $2\,\text{BDP}$ a $\text{BDP}$ el enlace nunca se vacía ($U = 1$); con $b < 1$ el enlace queda subutilizado parte de cada ciclo.
   - **Modelo de fluido numérico (`simulate_fluid`, paso $\Delta t = 1\text{ ms}$):**
     $$q(t) = \max(0,\ W(t) - \text{BDP}), \qquad \text{RTT}(t) = \text{RTT}_0 + \frac{q(t)}{C}, \qquad r(t) = \min\!\left(C,\ \frac{W(t)}{\text{RTT}(t)}\right)$$
     - **Reno:** si $q(t) < B$, $\dfrac{dW}{dt} = \dfrac{\text{MSS}}{\text{RTT}(t)}$; si $q(t) \ge B$, $W \leftarrow \max(2\,\text{MSS},\ 0.5\,W)$.
     - **Cubic (RFC 9438, $C_{\text{cub}} = 0.4$, $\beta = 0.7$):**
       $$K = \left(\frac{(W_{\max}/\text{MSS})(1-\beta)}{C_{\text{cub}}}\right)^{1/3}, \qquad W_{\text{cub}}(t) = \left(\frac{W_{\max}}{\text{MSS}} + C_{\text{cub}}(t - K)^3\right)\text{MSS}$$
       con piso *TCP-friendly* $\dfrac{dW_{\text{reno}}}{dt} = \alpha_{\text{cub}}\dfrac{\text{MSS}}{\text{RTT}(t)}$, $\alpha_{\text{cub}} = \dfrac{3(1-\beta)}{1+\beta} \approx 0.529$, tomando $W(t) = \max(2\,\text{MSS}, W_{\text{cub}}, W_{\text{reno}})$; si $q(t) \ge B$, $W_{\max} \leftarrow W$, $W \leftarrow \beta W$ y $t \leftarrow 0$.
   - **Regla de Appenzeller ($N$ flujos desincronizados):**
     $$B_{\min} = \frac{\text{BDP}}{\sqrt{N}} \iff b_{\min} = \frac{1}{\sqrt{N}} \qquad (b = 0.50 \text{ para } N=4;\ b = 0.25 \text{ para } N=16)$$
     *Parámetros de Linux:* `tc tbf limit` y `burst` en `r_bn` (cola FIFO drop-tail), ráfagas de envío sin *pacing* en Reno (en buffers de muy pocas tramas como $b = 0.05 \approx 8\text{ tramas}$ provoca pérdidas múltiples y *timeouts*), HyStart++/SACK/RACK y *pacing* interno de BBR.

3. **Fórmulas estadísticas y de validación (`analizar_t3.py`):**
   - Utilización media $U$ con IC 95 % $t$ de Student entre repeticiones y comparación directa contra $U_{\text{Reno}}(b)$, $U_{\text{fluido}}$ y $\bar{q}_{\text{fluido}}$ (cola medida en `cola.jsonl` tras `omit_s + 1` s).
   - **Métrica de sincronización entre $N$ flujos (`mean_flow_synchronization`):** correlación de Pearson media fuera de la diagonal entre las series de goodput por segundo $r_i(t)$ de los $N$ flujos:
     $$\bar{\rho}_{\text{sync}} = \frac{2}{N(N-1)}\sum_{1 \le i < j \le N} \text{corr}\!\big(r_i(t),\ r_j(t)\big)$$

---

## T4 — Pérdida aleatoria (`analizar_t4.py`)

1. **Nombre y objetivo:** *Pérdida aleatoria* — Contrastar la caída del goodput ante pérdidas aleatorias $p \in \{0.01\dots 5\}\%$ (RTT 20 y 100 ms) frente a Mathis, PFTK, Cubic RFC 9438 y BBR.

2. **Modelos teóricos y físicos (todos acotados por $\eta C$, con $\text{MSS} = 1448\text{ B}$):**
   - **Mathis (1997):**
     $$x_{\text{Mathis}} = \min\!\left(\eta C,\ \frac{\text{MSS}}{\text{RTT}}\sqrt{\frac{3}{2p}}\right) \propto p^{-0.50}$$
     *Significado:* régimen estacionario AIMD asumiendo solo recuperaciones rápidas sin *timeouts*.
   - **PFTK (Padhye et al. 1998, con $b_{\text{ack}} = 1$ y $T_0 = \max(0.2\text{ s},\ 4\,\text{RTT})$):**
     $$x_{\text{PFTK}} = \min\!\left(\eta C,\ \frac{\text{MSS}}{\text{RTT}\sqrt{\dfrac{2\,b_{\text{ack}}\,p}{3}} + T_0 \min\!\left(1,\ 3\sqrt{\dfrac{3\,b_{\text{ack}}\,p}{8}}\right) p(1 + 32p^2)}\right)$$
     *Significado:* incorpora la penalización por *timeouts* (RTO) a tasas de pérdida moderadas y altas.
   - **Cubic (RFC 9438, $C_{\text{cub}} = 0.4$, $\beta = 0.7$):**
     $$x_{\text{Cubic}} = \min\!\left(\eta C,\ \max\!\left(x_{\text{Mathis}},\ \text{MSS}\left(\frac{C_{\text{cub}}(3+\beta)}{4(1-\beta)}\right)^{1/4}\frac{1}{\text{RTT}^{1/4}\,p^{3/4}}\right)\right) \propto p^{-0.75}$$
     donde $\left(\frac{0.4\cdot 3.7}{4\cdot 0.3}\right)^{1/4} \approx 1.0538$.
   - **BBR v1 (cota de tasa útil):**
     $$x_{\text{BBR}} = \eta C\,(1 - p) \qquad (\text{pendiente teórica } \approx 0 \text{ en } \log p)$$
     *Parámetros de Linux:* SACK (`net.ipv4.tcp_sack=1`), RACK-TLP (`net.ipv4.tcp_recovery`, recupera múltiples pérdidas sin caer en RTO, por lo que un Linux moderno suele rendir mejor que PFTK clásico), `RTO_MIN = 200 ms`, *delayed ACK* y `tc netem loss p%` en `r_wan`.

3. **Fórmulas estadísticas y de validación (`analizar_t4.py`):**
   - Media e IC 95 % $t$ de Student del goodput medido por punto $(\text{RTT}, p, \text{alg})$.
   - **Regresión log-log del exponente de ley de potencia** en la región dominada por pérdida ($x < 0.85\,\eta C$):
     $$\log_{10}(x) = \gamma\,\log_{10}(p) + \beta_0, \qquad \text{IC 95\%}(\gamma) = \hat{\gamma} \pm t_{0.975,\,n-2}\,\text{SE}(\hat{\gamma})$$
     contrastando $\hat{\gamma}$ contra $-0.50$ (Reno), $-0.75$ (Cubic) y $0.00$ (BBR) junto con $R^2$.

---

## T5 — Equidad (`analizar_t5.py`)

1. **Nombre y objetivo:** *Equidad* — Medir la equidad intra-protocolo ($N \in \{2, 4, 8\}$), el sesgo por RTT heterogéneo ($\text{RTT}_1 = 20\text{ ms}$ vs $\text{RTT}_2 \in \{40, 80, 160\}\text{ ms}$) y la competencia inter-protocolo frente al tamaño de buffer $b \in \{0.25, 1, 4\}$.

2. **Modelos teóricos y físicos:**
   - **Índice de equidad de Jain (`jain_index`):**
     $$J(x_1,\dots,x_n) = \frac{\left(\sum_{i=1}^{n} x_i\right)^2}{n\sum_{i=1}^{n} x_i^2} \in \left[\frac{1}{n},\ 1\right]$$
     *Significado:* invariante a la escala; vale $1$ si todos los flujos obtienen igual tasa y $1/n$ si uno captura todo el enlace.
   - **Ley de sesgo por RTT:**
     $$\frac{x_1}{x_2} = \left(\frac{\text{RTT}_2}{\text{RTT}_1}\right)^a$$
     *Significado:* bajo pérdidas iguales (Mathis) $a = 1$; con pérdidas sincronizadas en cola drop-tail el crecimiento lineal en RTTs de Reno suele empujar $a \to 1\text{–}2$; Cubic mitiga el sesgo al crecer en función del tiempo real $t$; BBR puede mostrar $a < 0$ (favorecer al flujo de mayor RTT) por su mecanismo de estimación de *inflight*.
   - **Fracción capturada en competencia inter-protocolo:**
     $$\text{Share}_1(\%) = 100\cdot\frac{x_1}{x_1 + x_2}$$
     *Parámetros de Linux:* árbol `tc prio` (`priomap 2...2`) + dos `netem` + filtros `u32` por puerto TCP `5201`/`5202` (`dport` y `sport`) en `r_wan`, `tc tbf limit` en `r_bn` (buffers chicos $b=0.25$ favorecen a BBR; buffers profundos $b=4$ favorecen a Cubic/Reno) y dos servidores `iperf3 -s -J` en `srv`.

3. **Fórmulas estadísticas y de validación (`analizar_t5.py`):**
   - **Serie (a) intra:** Índice de Jain sobre los goodputs recortados por flujo (`per_stream_goodputs_mbit`) con media e IC 95 % $t$ de Student entre repeticiones.
   - **Serie (b) RTT:** verificación de `srtt₁` y `srtt₂` en `server_output_json` (`iperf_f1.json`, `iperf_f2.json`), IC 95 % de $x_1/x_2$ y estimación del exponente $a$ por regresión log-log:
     $$\log_{10}\!\left(\frac{x_1}{x_2}\right) = a\,\log_{10}\!\left(\frac{\text{RTT}_2}{\text{RTT}_1}\right) + c, \qquad \text{IC 95\%}(a) = \hat{a} \pm t_{0.975,\,n-2}\,\text{SE}(\hat{a})$$
   - **Serie (c) inter:** media e IC 95 % $t$ de Student de $\text{Share}_1(\%)$ e Índice de Jain para cada par (`cubic vs reno`, `bbr vs cubic`, `bbr vs reno`) en función de $b$.

---

# Parte 2 — Teoría de Colas HTTP (H1–H5)

## H1 — Caracterización del servicio (`analizar_h1.py`)

1. **Nombre y objetivo:** *Caracterización del servicio* — Validar la quema exacta de CPU con `time.thread_time()`, medir el costo fijo del handler ($s_0$) y de red/cliente ($c_0$), y caracterizar el efecto del *throttling* CFS bajo cupos del 100 %, 50 % y 25 %.

2. **Modelos teóricos y físicos:**
   - **Descomposición del tiempo de respuesta sin cola (lazo cerrado):**
     $$T_{\text{total}} = S + c_0, \qquad S = D + s_0, \qquad c_0 = T_{\text{resp}} - T_{\text{handler}}$$
     *Significado:* separa la demanda pura de CPU $D$, el costo base del handler vacío $s_0$ ($D=0$) y la latencia externa al servidor $c_0$ (red virtual + cliente `aiohttp`).
   - **Tiempo de handler bajo cupo CFS estricto (período $P_{\text{CFS}} = 10\text{ ms}$):**
     $$T_{\text{handler}}^{\text{teo}} \approx \frac{D}{\text{cupo}}, \qquad \text{cupo} = \frac{\text{cpu\_quota}}{\text{cpu\_period}} \in \{1.0,\ 0.5,\ 0.25\}$$
     *Significado:* cuando el contenedor agota `cpu_quota` dentro de la ventana de 10 ms, CFS lo suspende hasta el inicio del período siguiente, produciendo una distribución escalonada del tiempo de handler.
     *Parámetros de Linux:* `cpuset` exclusivo para `api1` (núcleo 3), `cpu_period=10000` (100 Hz), `cpu_quota` (`-1`, `5000`, `2500`), contadores `cpu.stat` (`usage_usec`, `nr_throttled`), `net.ipv4.tcp_slow_start_after_idle=0`, y escalado de frecuencia `acpi-cpufreq` / `schedutil`.

3. **Fórmulas estadísticas y de validación (`analizar_h1.py`):**
   - Regresión lineal (`stats.linregress`) de `handler_time` frente a $D$ (pendiente $\approx 1$, $R^2$) para comprobar linealidad de la quema de CPU.
   - Estimación de $s_0$ en $D = 0$ y de $c_0$ medio; media e IC 95 % $t$ de Student entre repeticiones; percentiles `p95` y `p99` de `handler_time` y media de `nr_throttled` por cupo CFS.

---

## H2 — Cola M/G/1 FIFO (`analizar_h2.py`, `analizar_http.py`, `correr_h2.py`)

1. **Nombre y objetivo:** *M/G/1 FIFO* — Contrastar el tiempo de respuesta de un servidor FastAPI FIFO de lazo abierto contra Pollaczek-Khinchine, Kingman y la simulación de Lindley al variar la variabilidad del servicio ($c_s^2 \in \{0, 1, 4\}$).

2. **Modelos teóricos y físicos:**
   - **Hiperexponencial $H_2$ balanceada con media $m$ y variabilidad $c^2 = 4$ (`sample_demands` en `app/generador.py`):**
     $$p_1 = \frac{1}{2}\!\left(1 + \sqrt{\frac{c^2 - 1}{c^2 + 1}}\right), \qquad m_1 = \frac{m}{2p_1}, \qquad m_2 = \frac{m}{2(1 - p_1)}$$
   - **Calibración de tasa de arribos con *overhead* HTTP (`correr_h2.py`):**
     $$\lambda = \frac{\rho_{\text{cfg}}}{E[D] + s_{\text{ovh}}}, \qquad s_{\text{ovh}} = 0.00075\text{ s}\ (0.75\text{ ms})$$
   - **Utilización real del cgroup y servicio efectivo (`analizar_h2.py`, `analizar_http.py`):**
     $$\rho_{\text{cgroup}} = \frac{\Delta\text{usage\_usec}}{10^6 \cdot \Delta t_{\text{real}}}, \qquad E[S_{\text{eff}}] = \frac{\rho_{\text{cgroup}}}{\lambda}, \qquad c_{s,\text{eff}}^2 = \frac{\text{Var}(S_{\text{med}})}{E[S_{\text{eff}}]^2}$$
   - **Fórmula de Pollaczek-Khinchine (M/G/1 FIFO) con latencia externa $c_0 = 2.2\text{ ms}$ (`pk_et`):**
     $$E[T]_{\text{P-K}} = E[S_{\text{eff}}]\!\left(1 + \frac{\rho_{\text{eff}}}{1 - \rho_{\text{eff}}}\,\frac{1 + c_{s,\text{eff}}^2}{2}\right) + c_0$$
     *(Casos particulares implementados en `analizar_http.py`: **M/M/1** con $c_s^2 = 1$: $E[S]/(1-\rho)+c_0$; **M/D/1** con $c_s^2 = 0$: $E[S](1 + \frac{\rho}{2(1-\rho)}) + c_0$).*
   - **Aproximación de Kingman (G/G/1 FIFO, `kingman_et`):**
     $$E[T]_{\text{Kingman}} = E[S_{\text{eff}}]\!\left(1 + \frac{\rho_{\text{eff}}}{1 - \rho_{\text{eff}}}\,\frac{c_a^2 + c_{s,\text{eff}}^2}{2}\right) + c_0, \qquad c_a^2 = \frac{\text{Var}(\Delta a_k)}{E[\Delta a_k]^2}$$
     *Parámetros de Linux:* aislamiento `cpuset` (`api1` en núcleo 3, `gen` en núcleo 2), *overhead* de *parsing* HTTP/Uvicorn ($s_{\text{ovh}}$), resolución del *event loop* de Linux (`epoll` $\sim 1\text{ ms}$, mitigado con espera híbrida `sleep` + `sleep(0)` en `generador.py`) y gobernador `schedutil`.

3. **Fórmulas estadísticas y de validación (`analizar_h2.py`, `analizar_http.py`):**
   - **Recursión de Lindley sobre la traza medida (`sim_lindley_fifo`):**
     $$d_k = \max(a_k,\ d_{k-1}) + s_k, \qquad T_k^{\text{sim}} = (d_k - a_k) + c_0$$
     *(Aísla el error de modelado respecto del azar muestral propio de cada realización finita).*
   - **Medias por lotes (*batch means*, $M = 20$ lotes) para series correlacionadas (`batch_means_ci`):**
     $$\bar{Y}_j = \frac{1}{m}\sum_{i \in \text{lote } j} T_i, \qquad \bar{T} \pm t_{0.975,\,M-1}\frac{s_{\bar{Y}}}{\sqrt{M}}$$
     *(Entre repeticiones independientes con $n \ge 2$ se aplica IC $t$ de Student).*
   - **Verificación de la Ley de Little (`little_law_metrics`) y doble utilización:**
     $$L_{\text{Little}} = \lambda \cdot \bar{T} \quad \text{vs} \quad L_{\text{emp}} = \frac{\sum_i T_i}{t_{\text{fin}} - t_{\text{ini}}}, \qquad \rho_{\text{req}} = \lambda E[S] \quad \text{vs} \quad \rho_{\text{cgroup}}$$
   - **Ajuste y ranking de distribuciones con `distfit` (`fit_sojourn_distfit`):** ajusta por máxima verosimilitud y ordena por RSS (*Residual Sum of Squares*) sobre `{expon, gamma, lognorm, weibull_min, pareto, genpareto, norm}` comparando `exp` (M/M/1) vs `h2` (cola pesada / alta varianza).

---

## H3 — Cola M/G/1-PS (`analizar_h3.py`, `analizar_http.py`, `correr_h3.py`)

1. **Nombre y objetivo:** *M/G/1-PS (Processor Sharing)* — Verificar la insensibilidad de $E[T]$ a la distribución de $S$ y la linealidad condicional $E[T \mid S=s]$ usando el *threadpool* de FastAPI + GIL.

2. **Modelos teóricos y físicos:**
   - **Insensibilidad y respuesta condicional en M/G/1-PS (`mm1_et` + $c_0 = 2.2\text{ ms}$):**
     $$E[T]_{\text{PS}} = \frac{E[S_{\text{eff}}]}{1 - \rho_{\text{eff}}} + c_0, \qquad E[T \mid S = s] = \frac{s}{1 - \rho}$$
     *Significado:* con $n$ trabajos presentes, cada uno recibe fracción $1/n$ del procesador; $E[T]$ depende únicamente de $E[S]$ (independiente de $c_s^2$) y los pedidos cortos no quedan bloqueados detrás de pedidos largos.
   - **Calibración de tasa y parámetros efectivos:** $\lambda = \rho_{\text{cfg}} / (E[D] + s_{\text{ovh}})$, $\rho_{\text{eff}} = \rho_{\text{cgroup}}$, $E[S_{\text{eff}}] = \rho_{\text{eff}} / \lambda$.
     *Parámetros de Linux y Python:* `sys.setswitchinterval(0.001)` (rodaja de 1 ms en el GIL), límite de hilos AnyIO ampliado a `total_tokens = 256` en `app/servicio.py` (sin esto, el límite por defecto de 40 hilos introduce una cola FIFO previa), costo de cambio de contexto entre hilos y saturación del *event loop* despachador a $\rho = 0.9$.

3. **Fórmulas estadísticas y de validación (`analizar_h3.py`, `analizar_http.py`):**
   - **Simulador exacto de PS dirigido por eventos (`sim_ps`):** mantiene el tiempo virtual acumulado $v$ que avanza a tasa $\dfrac{dv}{dt} = \dfrac{1}{m}$ cuando hay $m$ trabajos activos ($\Delta t = m\,\Delta v$), usando un `heapq` de tiempos virtuales de salida $v_{\text{fin},k} = v(a_k) + s_k$, y sumando $+ c_0$.
   - **Descomposición del tiempo:** compara `resp_time` total frente a `handler_time` y tiempo externo ($T_{\text{resp}} - T_{\text{handler}}$) para localizar demoras fuera del servicio.
   - **Prueba de linealidad condicional:** agrupa $S$ en 10 intervalos (hasta `p95`) y ajusta por regresión lineal (`stats.linregress`) $E[T \mid S]$ vs $S$, contrastando la pendiente empírica frente a $1/(1-\rho)$ y $R^2$.
   - **Medias por lotes (IC 95 %), Ley de Little, doble $\rho$ y ranking `distfit`** (`exp` vs `h2`).

---

## H4 — Tándem CPU → enlace (`analizar_h4.py`, `analizar_http.py`, `correr_h4.py`)

1. **Nombre y objetivo:** *Tándem CPU → enlace* — Contrastar dos colas en serie (CPU FIFO del servidor + enlace `tbf` de 25 Mbit/s con respuestas exponenciales) contra la forma producto de una Red de Jackson y un simulador de traza de 2 etapas.

2. **Modelos teóricos y físicos:**
   - **Dimensionamiento de tasa y tamaño medio de respuesta $E[R]$ (`correr_h4.py`):**
     $$\lambda = \frac{\rho_{\text{cpu}}}{E[D] + s_{\text{ovh}}}, \qquad E[R] = \frac{\rho_{\text{red}} \cdot (\eta C / 8)}{\lambda}, \qquad S_{2,k} = \frac{R_k}{\eta C / 8}$$
   - **Red de Jackson / Teorema de Burke (dos colas M/M/1 en serie, `mm1_et`):**
     $$E[T]_{\text{Jackson}} = \frac{E[S_{1,\text{eff}}]}{1 - \rho_{1,\text{eff}}} + \frac{E[S_2]}{1 - \rho_2} + c_0$$
     con $\rho_{1,\text{eff}} = \rho_{\text{cgroup}}$, $E[S_{1,\text{eff}}] = \rho_{\text{cgroup}}/\lambda$, $\rho_2 = \lambda E[S_2]$ y $c_0 = 2.2\text{ ms}$.
     *Significado:* bajo el teorema de Burke, la salida de la etapa CPU (M/M/1 estable) sigue siendo un proceso de Poisson, por lo que el enlace se comporta como una segunda M/M/1 independiente.
     *Parámetros de Linux:* `tc tbf rate 25mbit limit 2097152` en `r_bn`, `tc netem` (2 ms RTT) en `r_wan`, `net.ipv4.tcp_slow_start_after_idle=0` en `api1`, y multiplexado TCP de respuestas simultáneas (a diferencia de una cola estrictamente FIFO por respuesta entera, TCP intercala segmentos de distintas conexiones activas).

3. **Fórmulas estadísticas y de validación (`analizar_h4.py`, `analizar_http.py`):**
   - **Simulador de traza de tándem de 2 etapas (`sim_tandem_2stage`):**
     $$d_{1,k} = \max(a_k,\ d_{1,k-1}) + s_{1,k}, \qquad d_{2,k} = \max(d_{1,k},\ d_{2,k-1}) + s_{2,k}, \qquad T_k^{\text{sim}} = (d_{2,k} - a_k) + c_0$$
   - Error relativo medición vs simulación ($100\cdot(\bar{T}_{\text{med}} - \bar{T}_{\text{sim}})/\bar{T}_{\text{sim}}$), medias por lotes (IC 95 %), Ley de Little y verificación de $\rho_1$ ($\rho_{1,\text{med}}$ vs $\rho_{\text{cgroup}}$) y $\rho_2$.

---

## H5 — Balanceo con HAProxy (`analizar_h5.py`, `analizar_http.py`, `correr_h5.py`)

1. **Nombre y objetivo:** *Balanceo con HAProxy* — Comparar 5 políticas de despacho (`random`, `roundrobin`, `leastconn`, `random2`, `central`) sobre $K = 2$ servidores FIFO (`api1`, `api2`) frente a P-K, Erlang C y simuladores de traza.

2. **Modelos teóricos y físicos:**
   - **Calibración de carga y parámetros efectivos agregados ($K = 2$):**
     $$\lambda = \frac{K \cdot \rho_{\text{cfg}}}{E[D] + s_{\text{ovh}}}, \qquad \rho_{\text{cgroup}} = \frac{1}{K}\sum_{j=1}^{K}\rho_{\text{cgroup},j}, \qquad E[S_{\text{eff}}] = \frac{K \cdot \rho_{\text{cgroup}}}{\lambda}$$
   - **Política `random` ($K$ colas M/G/1 independientes con tasa $\lambda / K$, Pollaczek-Khinchine):**
     $$E[T]_{\text{random}} = E[S_{\text{eff}}]\!\left(1 + \frac{\rho_{\text{eff}}}{1 - \rho_{\text{eff}}}\,\frac{1 + c_{s,\text{eff}}^2}{2}\right) + c_0$$
   - **Cola central M/M/K (Fórmula de Erlang C, carga ofrecida $A = K\rho_{\text{eff}}$, `erlang_c` y `mmk_et`):**
     $$C(K, A) = \frac{\dfrac{A^K}{K!}\,\dfrac{1}{1 - \rho_{\text{eff}}}}{\displaystyle\sum_{i=0}^{K-1}\frac{A^i}{i!} + \frac{A^K}{K!}\,\dfrac{1}{1 - \rho_{\text{eff}}}}, \qquad E[T]_{\text{Erlang C}} = E[S_{\text{eff}}] + \frac{C(K, A)\,E[S_{\text{eff}}]}{K(1 - \rho_{\text{eff}})} + c_0$$
   - **Orden teórico esperado:** $\text{central} \le \text{leastconn} \lesssim \text{random(2)} < \text{roundrobin} < \text{random}$.
     *Parámetros de Linux y HAProxy:* `cpuset` dedicados para `api1` (núcleo 2) y `api2` (núcleo 3), `lb` + `gen` + routers en núcleo 1, `nbthread 1`, `option http-keep-alive`, y en `central` (`maxconn 1`) el tiempo muerto de ida y vuelta entre HAProxy y el backend al finalizar cada pedido antes de despachar el siguiente (encarece $E[S_{\text{eff}}]$ cuando $\rho = 0.9$).

3. **Fórmulas estadísticas y de validación (`analizar_h5.py`, `analizar_http.py`):**
   - **Simulador de traza multi-servidor (`sim_multiserver`):** ejecuta sobre $(a_k, s_k)$ las 5 políticas ideales (`central` mediante `heapq` de tiempos libres, `leastconn` y `random2` contando pedidos activos en vuelo) más el modo **`replay`**, que reproduce exactamente la asignación `server_id` tomada por HAProxy en cada pedido real.
   - **Balance real entre servidores:** fracción de pedidos enviados a `api1` ($\text{Share}_{\text{api1}} = 100 \cdot N_{\text{api1}} / N_{\text{tot}}$).
   - **Medias por lotes (IC 95 %) / $t$ de Student entre repeticiones y ranking `distfit`** sobre los *sojourn times* comparando `central` vs `random` al mayor $\rho$.
