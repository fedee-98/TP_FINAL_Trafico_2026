# Trabajo Final Tráfico 2026 — Enunciado

2026-11-04

## 1. Presentación

El trabajo final consiste en **construir una red emulada con contenedores, medir sobre ella software real y contrastar cada medición con un modelo analítico**, usando estadística para decidir si la diferencia es azar o un error del modelo.

Tiene dos partes que comparten la misma infraestructura:

| Parte | Qué se mide | Modelos a contrastar |
| --- | --- | --- |
| 1. TCP (T1–T5) | Goodput, cola, pérdida y equidad de Reno, Cubic y BBR con iperf3 | x = W/RTT, diente de sierra de Reno, modelo de fluido, Mathis, PFTK, Cubic, regla BDP/√N, índice de Jain |
| 2. Colas HTTP (H1–H5) | Tiempo de respuesta de un servicio FastAPI que consume CPU, solo y detrás de HAProxy | M/G/1 FIFO (Pollaczek-Khinchine), M/G/1-PS, Jackson, M/M/K (Erlang C), políticas de balanceo |

Cada experimento cierra el mismo triángulo:

$$
\text{modelo cerrado} \;\leftrightarrow\; \text{simulación alimentada con la traza medida} \;\leftrightarrow\; \text{medición}
$$

Al terminar, cada grupo debe poder responder, con números e intervalos de confianza, cuándo vale cada modelo y qué mecanismo lo rompe cuando falla.

**Objetivos de aprendizaje:**

1. Montar una red reproducible con Docker Compose y controlar retardo, pérdida, capacidad y buffer con `tc`.
2. Aislar recursos de CPU para que una medición de colas sea limpia.
3. Escribir un generador de carga de lazo abierto y un servicio con demanda de CPU controlada.
4. Diseñar corridas: repeticiones, orden aleatorio, descarte de transitorios.
5. Elegir la herramienta estadística según la estructura de los datos y justificarla.
6. Explicar cada desvío entre modelo y medición con un mecanismo concreto, no con "ruido".

**Modalidad:** grupos de hasta 3 integrantes (a confirmar por la cátedra). Ambas partes son obligatorias; las extensiones de la sección 9 suman puntos.



# GUIA Y SUGERENCIAS PARA EL DESARROLLO DEL TRABAJO FINAL



## 2. Entregables y evaluación

Se entrega un repositorio que **cualquiera pueda clonar y volver a correr** para obtener las mismas tablas.

**Entregables:**

- [ ] `compose.yaml`, `.env` y scripts de configuración (`tc`, rutas)
- [ ] Runner de experimentos (Python) que guarde un directorio por corrida con sus parámetros, sus datos crudos y la CPU consumida
- [ ] Script de análisis que lea los datos crudos y genere un `resumen.md` y los gráficos de cada experimento
- [ ] Datos crudos de todas las corridas (comprimidos si pesan mucho)
- [ ] Informe en PDF o Markdown (estructura abajo)
- [ ] `README` con los pasos exactos para reproducir todo

**Estructura del informe:**

1. Objetivo y preguntas
2. Teoría: los modelos que se contrastan, con sus supuestos
3. Emulación: topología, cómo se fija cada parámetro, verificación
4. Método estadístico: qué se usa y **por qué** (la sección 7 de este enunciado guía)
5. Resultados por experimento: tabla, gráfico, comparación con el modelo y explicación del desvío
6. Conclusiones
7. Amenazas a la validez

## 3. Infraestructura

Toda la red corre en una sola máquina Linux: **tres redes Docker unidas por dos routers**, uno que agrega retardo y pérdida y otro que es el cuello de botella.

**Topología mínima:**

- `cli` (cliente o generador de carga) en la red de acceso.
- `r_wan`: router con `tc netem` en sus dos interfaces. Pone la mitad del RTT en cada sentido, la pérdida solo en el sentido de los datos y jitter opcional.
- `r_bn`: router con `tc tbf` en la salida hacia el cliente. Fija la capacidad C y el buffer B (en bytes) de una cola FIFO drop-tail.
- `srv` (servidor iperf3) en la red de servidores. En la parte 2 lo reemplazan `lb` (HAProxy) y `api1..apiK` (servicio FastAPI).

```
 cli / gen ── net_acc ── r_wan ── net_core ── r_bn ── net_srv ── srv | lb | api1..K
 (cliente,     .1.0/24   netem:    .2.0/24    tbf:     .3.0/24   (iperf3, HAProxy,
  generador)             RTT/2 por            capacidad C,       FastAPI)
                         sentido,             buffer B,
                         jitter, p            FIFO drop-tail

 datos (iperf3 -R, respuestas HTTP):  servidor ──> r_bn (tbf) ──> r_wan (netem) ──> cliente
```

El cuello de botella es la salida de r\_bn hacia el cliente: ahí se forma la única cola que importa.

Usen un rango de direcciones de prueba (por ejemplo `198.18.0.0/15`, RFC 2544) y saquen la ruta por defecto de los contenedores: la red no debe tener salida a Internet.

**Herramientas de infraestructura:**

| Herramienta | Para qué | Detalle que importa |
| --- | --- | --- |
| Docker Engine + Compose | Contenedores, redes, IPs fijas | `cap_add: NET_ADMIN` en routers y nodos TCP; `sysctls` por contenedor; perfiles para separar las partes 1 y 2 |
| `tc netem` | Retardo, jitter, pérdida | Se aplica a la salida de una interfaz: RTT/2 en cada sentido. Subir `limit` para que netem no descarte |
| `tc tbf` | Capacidad y buffer del cuello de botella | `rate`, `burst` (ráfaga en bytes) y `limit` (buffer en bytes) |
| `ethtool -K` | Desactivar GRO, GSO y TSO | Así cada paquete es una trama real de 1514 B y los contadores de `tc` cuentan tramas |
| `ip route`, `sysctl` | Ruteo y opciones TCP | `net.ipv4.ip_forward=1` en routers; `tcp_slow_start_after_idle=0` en el servicio de la parte 2 |
| iperf3 | Tráfico TCP | `-R` (datos de srv a cli), `-C reno\|cubic\|bbr`, `-O` para omitir el arranque, `-J` para salida JSON, `-P N` para N flujos |
| ping | RTT | Usar la media del resumen final: cada muestra se imprime con 3 cifras significativas |
| HAProxy | Balanceador (parte 2) | `balance random`, `roundrobin`, `leastconn`, `random(2)`; `maxconn 1` por servidor arma una cola central |
| cgroups v2 | CPU por contenedor | `cpuset` (núcleo fijo) + `cpu_quota/cpu_period`; leer `cpu.stat` desde el host para medir CPU |

**Aislamiento de CPU.** En la parte 2 el servicio es una cola de CPU: si comparte núcleo con otro proceso, lo que se mide no es el modelo. Reglas:

1. Un núcleo para el host (Docker, scripts), otro para los routers, otro para el generador y otro para el balanceador.
2. Cada servidor medido en su propio núcleo, idealmente en otro grupo de caché (CCX o socket) que el generador.
3. Período CFS de 10 ms (`cpu_period: 10000`), no los 100 ms de Docker. Con 100 ms y un cupo de 50 %, el contenedor queda frenado 50 ms seguidos.
4. Si la máquina tiene pocos núcleos, bajen K en H5 y alarguen la demanda media de servicio. Documenten la asignación en el informe.

**Dos trampas conocidas de Docker** (Docker 28 o posterior con `br_netfilter` activo):

- Una red `internal: true` descarta el tráfico que viene de otra subred, y eso corta el tráfico ruteado por los routers. Usen redes no internas y quiten la ruta por defecto.
- Docker descarta los paquetes dirigidos a un contenedor que no entran por su propio bridge. Se desactiva por red con `driver_opts: com.docker.network.bridge.gateway_mode_ipv4: nat-unprotected`.

**Requisitos del host:** Linux con cgroups v2, al menos 4 núcleos (ideal 8), 8 GB de RAM y el módulo `tcp_bbr` disponible (`sudo modprobe tcp_bbr`).

## 4. Parte 1: TCP

Cinco experimentos, del más simple al más complejo. **T1 va primero y es obligatorio:** si la red no entrega lo configurado, ningún resultado posterior vale.

Condiciones comunes: C = 100 Mbit/s (o lo que la máquina sostenga sin que el host sea el cuello de botella), MTU 1500, sin offloads, `iperf3 -R`, al menos 3 repeticiones por punto y orden aleatorio de las corridas.

EL ALGORITMO BBR es OPCIONAL

### T1. Calibración de la emulación

**Pregunta:** ¿la red entrega la capacidad, el RTT, el jitter y la pérdida configurados?

- **Capacidad:** C ∈ {10, 25, 50, 100} Mbit/s × {Reno, Cubic, BBR}, RTT chico y buffer holgado. Comparen el goodput con η·C, donde η = 1448/1514. Expliquen de dónde sale η.
- **RTT:** RTT ∈ {0, 10, 50, 100, 200} ms y jitter ∈ {0, 2, 10} ms con 50 ms. Midan el RTT base sin netem y verifiquen RTT = configurado + base. Con jitter J, netem suma una normal por sentido: ¿qué desvío tiene el RTT? Prueben la forma de la distribución, no solo la media.
- **Pérdida:** p ∈ {0.1, 1, 5} % con UDP a tasa fija. Den el intervalo de confianza de la proporción y prueben si las pérdidas son independientes o vienen en ráfagas.

### T2. Ventana y BDP

**Pregunta:** ¿se cumple x = min(ηC, W/RTT)?

- **Ventana fija** (`iperf3 -w`): W ∈ {32 … 1024} kB × RTT ∈ {10, 20, 50, 100, 200} ms. Ajusten log x contra log(W/RTT) en la región limitada por ventana: la pendiente debe ser 1. Comparen usando el RTT configurado y el srtt que mide el emisor (`-J` lo trae). ¿Cuál explica mejor?
- Verifiquen la ventana efectiva: Linux no usa exactamente la ventana que se le pide.
- ¿Importa el algoritmo cuando manda la ventana?
- **Ventana libre** con buffer = BDP: ¿llenan el enlace Reno, Cubic y BBR? ¿Cuánta cola forma cada uno?

### T3. Tamaño del buffer

**Pregunta:** ¿cuánto buffer hace falta para llenar el enlace?

- **Un flujo,** RTT 20 ms, b = B/BDP ∈ {0.05, 0.1, 0.25, 0.5, 1, 2} × {Reno, Cubic, BBR}, 60 s. Comparen la utilización con la fórmula del diente de sierra de Reno y con un modelo de fluido que ustedes programen (Reno y Cubic).
- Muestreen la ocupación de la cola del tbf durante la corrida (`tc -s -j qdisc show`, cada 100 ms) y comparen la cola media con la del modelo.
- **N flujos Reno** (`-P N`), N ∈ {4, 16}, b ∈ {0.1, 0.25, 0.5, 1}. ¿Alcanza B = BDP/√N? ¿Se sincronizan los flujos?

### T4. Pérdida aleatoria

**Pregunta:** ¿cómo cae el goodput con la pérdida?

- RTT ∈ {20, 100} ms × p ∈ {0.01, 0.1, 0.5, 1, 2, 5} % × {Reno, Cubic, BBR}, buffer = BDP.
- Comparen con Mathis, PFTK, Cubic (RFC 9438) y BBR ≈ ηC(1 − p). Estimen la pendiente de log x contra log p y comparen con la teórica de cada modelo.
- ¿Por qué un modelo más completo podría predecir peor que uno simple sobre un Linux moderno?

### T5. Equidad (Opcional)

**Pregunta:** ¿se reparten el enlace los flujos que lo comparten?

- **(a)** N ∈ {2, 4, 8} flujos del mismo algoritmo, mismo RTT, B = BDP. Índice de Jain.
- **(b)** Dos flujos del mismo algoritmo con RTT 20 ms y RTT₂ ∈ {40, 80, 160} ms. Estimen el exponente a en x₁/x₂ = (RTT₂/RTT₁)^a y comparen con la teoría. Pista: con dos instancias de netem bajo un `prio` y un filtro `u32` por puerto TCP, cada flujo puede tener su propio RTT.
- **(c)** Dos algoritmos distintos (Cubic contra Reno, BBR contra Cubic, BBR contra Reno) con b ∈ {0.25, 1, 4}. ¿Quién gana y cómo depende del buffer?

## 5. Parte 2: colas HTTP

Se construye un **servicio web cuya demanda de CPU se controla exactamente** y un **generador de carga de lazo abierto**, y se mide el tiempo de respuesta contra modelos de colas. Los pedidos HTTP cruzan los mismos routers que en la parte 1.

### Piezas a construir

**Servicio (FastAPI).** Un endpoint `GET /t?d=D&r=R` que consume exactamente D segundos de CPU y responde R bytes.

- La quema se mide con `time.thread_time()`, que solo avanza mientras el hilo corre. `time.sleep(D)` no sirve: no consume CPU y no forma cola.
- La respuesta devuelve en cabeceras la CPU consumida y los instantes de entrada y salida del handler. Sirven para separar el tiempo de servicio de la espera.
- Dos modos de atención:
  - **FIFO:** handler `async def`. La quema bloquea el único event loop, así que los pedidos se atienden de a uno, en orden.
  - **PS:** handler `def`, que FastAPI corre en su threadpool. Los hilos se turnan el GIL cada `sys.setswitchinterval()`; con 1 ms esto se aproxima a PS. Suban el límite del threadpool (por defecto 40).

**Generador (asyncio + aiohttp).** Lazo abierto con llegadas de Poisson.

- Los instantes de llegada se sortean **de antemano** y no dependen de las respuestas: cada pedido es una tarea independiente. Un lazo cerrado (esperar la respuesta para mandar el siguiente) no es una cola M/G/1.
- Demanda D con media fija y tres distribuciones: determinista, exponencial e hiperexponencial H₂ con c² = 4.
- Registren para cada pedido el instante programado, el de envío real y el de respuesta. El event loop despierta con resolución de \~1 ms: midan cuánto se atrasan los envíos y si las llegadas reales siguen siendo Poisson.
- Descarten un calentamiento (10 s) y usen conexiones keep-alive ya abiertas.

**Medición de CPU.** Lean `cpu.stat` (`usage_usec`, `nr_throttled`) del cgroup de cada contenedor antes y después de cada corrida. La utilización debe coincidir por dos caminos: ρ = λ·E\[S\] desde los pedidos y ρ = CPU del cgroup / duración.

### H1. Caracterización del servicio

- Pedidos de a uno (lazo cerrado, sin cola) con D ∈ {0, 1, 2, 5, 10, 20} ms en ambos modos. ¿La CPU consumida es D? ¿Cuánto cuesta un pedido vacío (s₀)? El tiempo de servicio del modelo es S = D + s₀.
- ¿Cuánto de la latencia está fuera del servidor (red y cliente, c₀)?
- Cupo de CPU de 100, 50 y 25 %: ¿cuánto tarda el handler? Expliquen la cola de la distribución con el funcionamiento de CFS.

### H2. M/G/1 FIFO

- Modo FIFO, E\[D\] = 10 ms, ρ ∈ {0.5, 0.7, 0.8, 0.9} × {det, exp, H₂}, al menos 120 s y 2 repeticiones.
- Comparen E\[T\] con Pollaczek-Khinchine usando los momentos **medidos** de S, y con una simulación de Lindley alimentada con los envíos y servicios medidos.
- ¿Se ve el efecto de c² que predice P-K?

### H3. M/G/1-PS

- Modo PS, ρ ∈ {0.5, 0.7, 0.9} × {det, exp, H₂}.
- ¿Es E\[T\] insensible a la distribución de S? ¿Es E\[T|S\] lineal con pendiente 1/(1−ρ)?
- Si el modelo falla a algún ρ, busquen dónde se va el tiempo: comparen el tiempo dentro del handler con el tiempo total.

### H4. Tándem CPU → enlace

- El servicio responde R bytes con R exponencial, y el tbf limita el enlace (por ejemplo 25 Mbit/s, buffer holgado).
- Combinaciones de ρ\_cpu y ρ\_red ∈ {0.5, 0.7}. Comparen con Jackson (dos M/M/1 en serie) y con una simulación de traza de dos etapas.

### H5. Balanceo con HAProxy

- K ∈ {2, 4} servidores FIFO (un núcleo cada uno), D \~ Exp(10 ms), ρ ∈ {0.6, 0.9}.
- Políticas: `random`, `roundrobin`, `leastconn`, `random(2)` y cola central (`leastconn` con `maxconn 1`).
- Comparen con P-K (random), Erlang C (central) y una simulación de cada política con la traza. ¿Se cumple el orden teórico?
- Midan cuántos pedidos recibió cada servidor. Si el reparto no es el esperado, simulen con la asignación que hizo HAProxy.
- Con `maxconn 1`, ¿queda el servidor ocioso entre un pedido y el siguiente? ¿Cuánto pesa eso a ρ alto?

## 6. Conceptos teóricos

Estos son los modelos que el informe tiene que presentar con sus supuestos. Para cada uno, pregúntense: **¿qué supone, y qué de mi sistema real puede violarlo?**

### 6.1 TCP

**Ley de Little y producto ancho de banda × retardo.** Los bytes en vuelo son tasa × RTT. De ahí sale el límite por ventana:

$$
x = \min\!\left(\eta C,\ \frac{W}{RTT}\right), \qquad \eta = \frac{1448}{1514}, \qquad BDP = C \cdot RTT_0
$$

**AIMD y diente de sierra de Reno.** +1 MSS por RTT, ventana a la mitad al perder. Con un flujo y buffer B = b·BDP: si b ≥ 1 el enlace nunca se vacía (regla buffer = BDP); si b < 1, la utilización media es

$$
U(b) = \frac{3}{4}\,\frac{(1+b)^2}{1+b+b^2}
$$

Dedúzcanla: es un buen ejercicio de modelado.

**Cubic.** Ventana cúbica en el tiempo desde la última pérdida, w(t) = 0.4 (t − K)³ + W\_max, con retroceso β = 0.7 y una región "TCP-friendly" que nunca crece más lento que Reno.

**Modelo de fluido.** Integrar numéricamente la ventana (dW/dt) con RTT(t) = RTT₀ + cola/C, y la pérdida cuando la cola supera B. Da utilización y cola media.

**Regla √N** (Appenzeller et al. 2004). Con N flujos desincronizados, la ventana total fluctúa como 1/√N y alcanza B = BDP/√N. Si los flujos se sincronizan, la regla no vale.

**Throughput con pérdida aleatoria:**

$$
x_{\text{Mathis}} = \frac{MSS}{RTT}\sqrt{\frac{3}{2p}}
$$

PFTK (Padhye et al. 1998) agrega los timeouts. Cubic (RFC 9438) tiene otra ley de potencia en su región cúbica. BBR v1 estima ancho de banda y RTT mínimo y no reacciona a la pérdida.

**Equidad.** Índice de Jain:

$$
J = \frac{\left(\sum_i x_i\right)^2}{n \sum_i x_i^2} \in \left[\tfrac{1}{n},\, 1\right]
$$

Sesgo por RTT: con pérdidas sincronizadas, Mathis da x₁/x₂ = RTT₂/RTT₁.

### 6.2 Teoría de colas

**Ley de Little:** E\[N\] = λ E\[T\], sin supuestos de distribución.

**PASTA:** las llegadas de Poisson ven el estado promedio del sistema. Es la base de la fórmula de P-K.

**M/G/1 FIFO, Pollaczek-Khinchine.** La espera es proporcional a (1 + c²)/2:

$$
E[T] = E[S] + \frac{\lambda E[S^2]}{2(1-\rho)} = E[S]\left(1 + \frac{\rho}{1-\rho}\cdot\frac{1+c_s^2}{2}\right)
$$

**Recursión de Lindley.** La salida del pedido k en una FIFO es d\_k = max(a\_k, d\_{k−1}) + s\_k. Es exacta para cualquier traza y es el núcleo de la simulación de traza.

**M/G/1-PS e insensibilidad.** Con n pedidos presentes, cada uno recibe 1/n del servidor:

$$
E[T \mid S = s] = \frac{s}{1-\rho}, \qquad E[T] = \frac{E[S]}{1-\rho}
$$

No depende de la distribución de S, solo de su media.

**Redes de Jackson y teorema de Burke.** La salida de una M/M/1 estable es Poisson, así que en un tándem cada nodo se comporta como una M/M/1 aislada (forma producto):

$$
E[T] = \frac{E[S_1]}{1-\rho_1} + \frac{E[S_2]}{1-\rho_2}
$$

**M/M/K y Erlang C.** Cola central con K servidores; A = λE\[S\], ρ = A/K:

$$
C(K,A) = \frac{\dfrac{A^K}{K!}\dfrac{1}{1-\rho}}{\displaystyle\sum_{i=0}^{K-1}\frac{A^i}{i!} + \frac{A^K}{K!}\dfrac{1}{1-\rho}}, \qquad E[T] = E[S] + \frac{C(K,A)\,E[S]}{K(1-\rho)}
$$

**Políticas de despacho:**

| Política | Modelo | Idea clave |
| --- | --- | --- |
| random | K colas M/G/1 con λ/K | Partir un Poisson al azar da Poisson; no aprovecha tener K servidores |
| roundrobin | K colas E\_K/G/1 | Llegadas más regulares que Poisson (c² = 1/K), pero no mira la carga |
| leastconn (JSQ) | Sin forma cerrada | A la cola más corta; cerca de la cola central |
| random(2) | Asintótico (Mitzenmacher) | La cola de la distribución cae doble-exponencial con solo 2 consultas |
| central | M/G/K (Erlang C si exponencial) | Ningún servidor ocioso mientras alguien espera |

El orden esperado es central ≤ leastconn ≲ random(2) < roundrobin < random. Calculen cuánto se gana por agrupar servidores con ρ = 0.9.

## 7. Guía estadística

La regla de oro: **cada herramienta se elige por una propiedad de los datos, y el informe dice cuál.** Un intervalo de confianza calculado con el supuesto equivocado es peor que no tenerlo.

| Situación | Herramienta | Por qué | Error típico a evitar |
| --- | --- | --- | --- |
| Una magnitud por corrida (goodput, utilización, E\[T\]), pocas repeticiones | IC t de Student entre repeticiones | Las repeticiones son independientes por construcción; n es chico (t, no normal) | Calcular el IC con los intervalos de 1 s de una misma corrida |
| Serie dentro de una corrida (tiempos de respuesta consecutivos) | Medias por lotes (batch means, \~20 lotes) | Los tiempos consecutivos en una cola están correlacionados; las medias de lotes largos son casi independientes | Usar s/√n con todos los pedidos: el IC queda varias veces más angosto que el real |
| ¿Son independientes los intervalos de iperf3? | Autocorrelación de lag 1 | Justifica (o no) tratarlos como muestras independientes | Suponer independencia sin mirarla |
| ¿La media coincide con el valor teórico? | Prueba t de una muestra + tamaño del error | Con varianzas mínimas, todo sesgo es significativo | Confundir significancia estadística con importancia práctica: informen el error en % |
| Efecto de dos factores (C × algoritmo) | ANOVA de dos factores | Separa efectos principales e interacción | No verificar normalidad (Shapiro-Wilk) y homocedasticidad (Levene) |
| Supuestos del ANOVA no se cumplen | Kruskal-Wallis | Compara rangos, no supone normalidad | Olvidar que con 3 repeticiones por grupo el menor p posible es 0.027 |
| ¿Tiene la distribución la forma teórica? (jitter normal, interllegadas exponenciales) | Kolmogorov-Smirnov | Prueba la forma completa, no solo media y desvío | Estimar los parámetros de la misma muestra sin advertirlo (corresponde Lilliefors); con 10⁴ muestras, KS detecta desvíos mínimos |
| Proporción (pérdida) | IC exacto de Clopper-Pearson | Mantiene la cobertura con p chico | Usar Wald (±1.96√(p(1−p)/n)) con pocas pérdidas |
| ¿Misma p entre repeticiones? | χ² de homogeneidad | Tabla perdidos/entregados × repeticiones |  |
| ¿Pérdidas independientes o en ráfagas? | Índice de dispersión por intervalo (Var/media) | Binomial: vale 1 − p; mayor indica ráfagas |  |
| Leyes de potencia (x ∝ p^−½, x ∝ W/RTT) | Regresión lineal en log-log, IC de la pendiente | La pendiente es el exponente: valida la forma del modelo | Ajustar fuera de la región donde el modelo aplica (por ejemplo, donde manda C) |
| Separar azar de error de modelo (parte 2) | Simulación alimentada con la traza | Misma variabilidad muestral que la medición; la diferencia es error de modelado | Comparar solo contra la fórmula a ρ alto, donde una corrida de 120 s varía ±40 % |
| Reparto entre flujos | Índice de Jain | Invariante a la escala, entre 1/n y 1 |  |

**Diseño de las corridas:**

1. **Repeticiones independientes:** semilla distinta por repetición, reproducible (derivada del nombre de la corrida, no de `hash()` de Python, que cambia entre ejecuciones).
2. **Orden aleatorio** de las corridas: una deriva lenta (temperatura, frecuencia de CPU) no debe confundirse con un factor.
3. **Transitorios:** descarten el arranque (`iperf3 -O` y el primer intervalo informado; calentamiento en HTTP). Verifiquen en un gráfico que lo descartado alcanza.
4. **Duración:** a ρ alto, la correlación dura cientos de pedidos. Usen los lotes para comprobar que la corrida es lo bastante larga.
5. **Verificación de simuladores:** antes de usar un simulador de traza, valídenlo con datos sintéticos contra la fórmula cerrada (M/M/1, M/D/1, Erlang C).

## 8. Guía de Python

Python 3.11 o posterior, en un entorno virtual con versiones fijadas en `requirements.txt`. Separen tres programas: **runner** (corre y guarda), **análisis** (lee lo guardado y calcula) y **servicio/generador** (corren dentro de los contenedores).

**Bibliotecas:**

| Biblioteca | Uso |
| --- | --- |
| `subprocess` | Llamar a `docker exec`, `docker compose`, `tc` desde el runner |
| `json`, `pathlib` | Leer la salida `-J` de iperf3 y `tc -j`; un directorio por corrida |
| `numpy` | Generar llegadas y servicios (`np.random.default_rng(semilla)`), arrays |
| `pandas` | Tablas de corridas, `groupby` por factores, exportar CSV |
| `scipy.stats` | `t.ppf`, `ttest_1samp`, `kstest`, `shapiro`, `levene`, `kruskal`, `chi2_contingency`, `linregress`, `beta.ppf` (Clopper-Pearson) |
| `statsmodels` | ANOVA de dos factores (`ols` + `anova_lm`) |
| `matplotlib` | Gráficos (escalas log donde corresponda, barras de error con el IC) |
| `fastapi` + `uvicorn` | Servicio de la parte 2 |
| `aiohttp` + `asyncio` | Generador de carga de lazo abierto |
| `heapq` | Simuladores de traza (PS, K servidores, cola central) |

**Estructura sugerida:**

```
compose.yaml  .env  Dockerfile  requirements.txt  README.md
config/   router.sh  tc.sh  cola.py
app/      servicio.py  generador.py
correr.py          # runner parte 1:  ./correr.py t3-buffer
correr_http.py     # runner parte 2
analizar.py        # análisis parte 1 -> results/<exp>/resumen.md + png
analizar_http.py   # análisis parte 2 + simuladores de traza
results/<exp>/<serie>/<corrida>/meta.json  iperf.json | pedidos.csv | cola.txt
```

**Buenas prácticas de medición:**

1. **Un directorio por corrida** con `meta.json`: parámetros, semilla, hora, CPU de cada cgroup, estado de `tc`. El runner saltea las corridas que ya lo tienen: si la máquina se cuelga, se retoma sin repetir.
2. **Guarden datos crudos, no promedios.** El análisis se rehace muchas veces; las corridas, no.
3. **El runner no analiza; el análisis no corre nada.** Así el análisis se puede corregir y volver a correr en segundos.
4. **Corran el análisis en el núcleo del host** (`taskset -c 0`), nunca durante una medición en los núcleos medidos.
5. **Una corrida fallida no frena la serie:** capturen la excepción, anótenla y sigan.
6. **Chequeos de cordura en cada corrida:** utilización ≤ 1, CPU por cgroup razonable, sin errores HTTP, cantidad de pedidos esperada.

**Pistas para el código:**

- Quema de CPU: un bucle que hace trabajo aritmético y consulta `time.thread_time()` cada \~10 µs hasta llegar a D.
- Espera precisa en asyncio: `asyncio.sleep` hasta \~1 ms antes del instante objetivo y después `await asyncio.sleep(0)` en bucle. Midan el atraso resultante.
- Hiperexponencial balanceada con media m y c²: p₁ = ½(1 + √((c²−1)/(c²+1))), medias m/(2p₁) y m/(2(1−p₁)).
- Lindley en cinco líneas: `libre = max(a[k], libre) + s[k]; T[k] = libre - a[k]`.
- iperf3 `-R`: el primer intervalo después de `-O` llega inflado (incluye datos en vuelo). Descártenlo.

## 9. Consejos, errores frecuentes y extensiones

**El presupuesto de tiempo es real:** las dos partes completas, con 2 o 3 repeticiones, llevan entre 8 y 12 horas de máquina. Prueben cada serie con una corrida corta antes de lanzarla entera, y dejen las series largas corriendo de noche con un script que las encadene.

**Errores frecuentes:**

| Síntoma | Causa probable | Qué hacer |
| --- | --- | --- |
| Goodput por encima de ηC en el primer intervalo | El primer intervalo de `-R` incluye datos en vuelo | Descartarlo siempre |
| RTT redondeado al ms por encima de 100 ms | ping imprime 3 cifras significativas | Usar la media del resumen de ping o una sonda propia |
| BBR no disponible dentro del contenedor | Módulo `tcp_bbr` no cargado en el host | `sudo modprobe tcp_bbr` |
| No hay tráfico entre redes | Redes `internal` o protección de acceso directo de Docker | Ver las dos trampas de la sección 3 |
| La cola de CPU no coincide con nada | Servicio y generador en el mismo núcleo, o cupo con período de 100 ms | `cpuset` separados; `cpu_period` 10 ms |
| Interllegadas no exponenciales | El event loop despierta cada \~1 ms | Espera híbrida (sleep + sleep(0)) y medir el atraso |
| Resultados que cambian entre corridas "iguales" | `hash()` de Python cambia de semilla en cada ejecución | Derivar semillas con `zlib.crc32` del nombre |
| Una verificación con `pgrep -f` siempre da verdadero | Dentro de `sh -c`, el patrón coincide con el propio shell | Buscar por nombre exacto (`pgrep -x`) y filtrar los argumentos |
| IC muy angosto en tiempos de respuesta | Se trató como independiente una serie correlacionada | Medias por lotes |

**Preguntas guía para el informe:**

1. ¿Qué parte del desvío de BBR respecto de ηC se explica por su mecanismo de sondeo del RTT mínimo?
2. ¿Por qué con buffers de muy pocas tramas Reno puede rendir mucho menos de lo que predice el diente de sierra?
3. ¿Se sincronizan los flujos Reno en su cuello de botella? ¿Cómo lo saben?
4. En el servidor PS, ¿quién despacha los pedidos a los hilos, y qué pasa con ese despacho cuando hay muchos hilos ocupados?
5. ¿Qué diferencia hay entre la política `random` teórica y la que implementa HAProxy?
6. ¿Qué costo tiene una cola central real que el modelo M/G/K no tiene?

**Extensiones opcionales** (suman puntos):

- Barrido de capacidad más alto (250, 500 Mbit/s) y medición del costo de softirq de los routers: ¿cuándo pasa el host a ser el cuello de botella?
- AQM: reemplazar el drop-tail por `fq_codel` o RED y repetir T3 y T5.
- BBR v2/v3 si el kernel lo trae: ¿cambian T4 y T5?
- Lazo cerrado en la parte 2 (N clientes con tiempo de pensar) contra el análisis de valor medio (MVA).
- Fijar la frecuencia de la CPU (governor `performance`, sin boost) y medir cuánto cambia el costo fijo por pedido.
- Captura con `tcpdump` y estimación de λ y del tiempo de servicio solo desde la red.

## 10. Bibliografía

Referencias citadas de memoria, sin enlaces; verifiquen la edición disponible en la biblioteca.

**TCP:**

- Mathis, M., Semke, J., Mahdavi, J., Ott, T. (1997). *The macroscopic behavior of the TCP congestion avoidance algorithm*. ACM CCR.
- Padhye, J., Firoiu, V., Towsley, D., Kurose, J. (1998). *Modeling TCP throughput: a simple model and its empirical validation*. SIGCOMM.
- Ha, S., Rhee, I., Xu, L. (2008). *CUBIC: a new TCP-friendly high-speed TCP variant*. ACM SIGOPS OSR. RFC 9438 (2023).
- Cardwell, N. et al. (2016). *BBR: congestion-based congestion control*. ACM Queue 14(5).
- Appenzeller, G., Keslassy, I., McKeown, N. (2004). *Sizing router buffers*. SIGCOMM.
- Villamizar, C., Song, C. (1994). *High performance TCP in ANSNET*. ACM CCR.
- Jain, R., Chiu, D., Hawe, W. (1984). *A quantitative measure of fairness and discrimination for resource allocation in shared computer systems*. DEC TR-301.
- Hock, M., Bless, R., Zitterbart, M. (2017). *Experimental evaluation of BBR congestion control*. ICNP.
- Ware, R., Mukerjee, M., Seshan, S., Sherry, J. (2019). *Modeling BBR's interactions with loss-based congestion control*. IMC.

**Teoría de colas:**

- Kleinrock, L. (1975, 1976). *Queueing Systems*, vol. I y II. Wiley.
- Harchol-Balter, M. (2013). *Performance Modeling and Design of Computer Systems*. Cambridge University Press.
- Haverkort, B. (1998). *Performance of Computer Communication Systems: A Model-Based Approach*. Wiley.
- Mitzenmacher, M. (2001). *The power of two choices in randomized load balancing*. IEEE TPDS.

**Estadística y simulación:**

- Law, A. M., Kelton, W. D. *Simulation Modeling and Analysis*. McGraw-Hill (capítulo de análisis de salida: medias por lotes).
- Jain, R. (1991). *The Art of Computer Systems Performance Analysis*. Wiley (diseño de experimentos, ANOVA, comparación de sistemas).

**Documentación de herramientas:** `man tc-netem`, `man tc-tbf`, documentación de iperf3, de Docker Compose, de cgroups v2 (`Documentation/admin-guide/cgroup-v2.rst` del kernel), de HAProxy (`balance`, `maxconn`), de FastAPI y de aiohttp.
