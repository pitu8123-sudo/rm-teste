import PhotosUI
import SwiftUI

struct ContentView: View {
    @State private var prompt = ""
    @State private var selectedImage: UIImage?
    @State private var pickerItem: PhotosPickerItem?
    @State private var width = 10.0
    @State private var height = 10.0
    @State private var colors = 7
    @State private var spacing = 0.40
    @State private var outline = true
    @State private var status = "Crie uma imagem ou escolha uma da biblioteca."
    @State private var isWorking = false
    @State private var pesURL: URL?
    @State private var showShare = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 18) {
                    Image("app-thumbnail")
                        .resizable()
                        .scaledToFit()
                        .frame(width: 160, height: 160)
                        .clipShape(RoundedRectangle(cornerRadius: 28))
                    Text("Matriz Mágica")
                        .font(.largeTitle.bold())
                    Text("IA pública + conversão PES")
                        .foregroundStyle(.secondary)
                    TextField("Descreva o desenho", text: $prompt, axis: .vertical)
                        .textFieldStyle(.roundedBorder)
                        .lineLimit(3...6)
                    Button("Criar imagem com IA") {
                        Task { await createImage() }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(isWorking || prompt.trimmingCharacters(in: .whitespaces).count < 5)

                    PhotosPicker("Escolher imagem da biblioteca", selection: $pickerItem, matching: .images)
                        .onChange(of: pickerItem) { _, item in
                            Task { await loadImage(item) }
                        }

                    if let selectedImage {
                        Image(uiImage: selectedImage)
                            .resizable()
                            .scaledToFit()
                            .frame(maxHeight: 280)
                            .clipShape(RoundedRectangle(cornerRadius: 18))
                    }

                    LabeledContent("Largura máxima (cm)", value: width.formatted(.number.precision(.fractionLength(1))))
                    Slider(value: $width, in: 1...10)
                    LabeledContent("Altura máxima (cm)", value: height.formatted(.number.precision(.fractionLength(1))))
                    Slider(value: $height, in: 1...10)
                    Stepper("Cores: \(colors)", value: $colors, in: 2...16)
                    LabeledContent("Espaçamento (mm)", value: spacing.formatted(.number.precision(.fractionLength(2))))
                    Slider(value: $spacing, in: 0.20...1.00)
                    Toggle("Contornar detalhes", isOn: $outline)

                    Button("Gerar matriz PES") {
                        Task { await generatePES() }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(isWorking || selectedImage == nil)

                    if let pesURL {
                        ShareLink(item: pesURL, preview: SharePreview("matriz-magica.pes")) {
                            Label("Salvar/compartilhar PES", systemImage: "square.and.arrow.up")
                        }
                        .buttonStyle(.bordered)
                    }
                    Text(status)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                }
                .padding()
            }
            .navigationTitle("Matriz Mágica")
            .overlay {
                if isWorking {
                    ProgressView("Processando...")
                        .padding()
                        .background(.ultraThinMaterial)
                        .clipShape(RoundedRectangle(cornerRadius: 14))
                }
            }
        }
    }

    private func createImage() async {
        isWorking = true
        status = "Criando a imagem..."
        do {
            selectedImage = try await APIClient.shared.generateImage(prompt: prompt)
            status = "Imagem criada. Ajuste os parâmetros e gere o PES."
        } catch {
            status = error.localizedDescription
        }
        isWorking = false
    }

    private func loadImage(_ item: PhotosPickerItem?) async {
        guard let item,
              let data = try? await item.loadTransferable(type: Data.self),
              let image = UIImage(data: data) else {
            return
        }
        selectedImage = image
        status = "Imagem pronta para digitalização."
    }

    private func generatePES() async {
        guard let selectedImage else { return }
        isWorking = true
        status = "Criando os pontos..."
        do {
            let data = try await APIClient.shared.digitize(
                image: selectedImage,
                width: width,
                height: height,
                colors: colors,
                spacing: spacing,
                outline: outline
            )
            let url = FileManager.default.temporaryDirectory.appendingPathComponent("matriz-magica.pes")
            try data.write(to: url)
            pesURL = url
            status = "Arquivo PES pronto. Use Salvar/compartilhar."
        } catch {
            status = error.localizedDescription
        }
        isWorking = false
    }
}
