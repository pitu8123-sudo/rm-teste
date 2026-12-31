# Matriz Mágica — Android Offline

Projeto Android separado para executar localmente o motor PES da versão 1.1.

## Objetivo
- Escolher uma imagem da galeria.
- Ajustar largura, altura, cores, espaçamento e contorno.
- Gerar o arquivo PES no próprio aparelho, sem chamar o Render.
- Salvar o PES pelo seletor de arquivos do Android e compartilhar/abrir no Artspira.

## Arquitetura
- Kotlin: interface Android e seleção/salvamento de arquivos.
- Chaquopy: incorpora Python ao APK.
- Python: executa `digitizer.py` e o motor `engine.py` copiado da branch `matriz-magica-v1-1-test`.
- OpenCV, NumPy, Pillow, scikit-image e pyembroidery são empacotados no APK.

## Build
Abra esta pasta no Android Studio com JDK 17 e sincronize o Gradle. O primeiro build precisa de internet para baixar Gradle, Android SDK e pacotes Python. Depois de instalado, a geração de matrizes é local e não depende de internet.

Também existe um workflow em GitHub Actions para compilar o APK de depuração e publicar o APK como artefato.

## Estado
Estrutura inicial criada. O APK ainda precisa passar pelo build e por testes em aparelho Android real, especialmente importação de bibliotecas nativas, geração PES e abertura no Artspira. Não distribuir como versão final antes desses testes.

## Preservação
Esta branch não altera a branch aprovada `matriz-magica-v1-1-test` nem os serviços Render existentes.

## Diferença para o site
O APK offline continua gerando PES localmente a partir de uma imagem escolhida pela pessoa e não exige conta, internet ou chave OpenAI. A criação de ilustrações por texto com IA é uma função somente do site conectado; ela depende de `OPENAI_API_KEY`. O restante do motor PES e as opções de contorno, tamanho, cores e espaçamento do aplicativo Android não são alterados.
