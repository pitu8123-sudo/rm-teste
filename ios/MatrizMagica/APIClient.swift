import Foundation
import UIKit

enum APIError: LocalizedError {
    case invalidResponse
    case server(String)
    case invalidImage

    var errorDescription: String? {
        switch self {
        case .invalidResponse:
            return "Resposta inválida do servidor."
        case .server(let message):
            return message
        case .invalidImage:
            return "A resposta não continha uma imagem válida."
        }
    }
}

final class APIClient {
    static let shared = APIClient()
    private let baseURL = URL(string: "https://matriz-magica-vs-rm.onrender.com")!
    private let session = URLSession.shared

    func generateImage(prompt: String) async throws -> UIImage {
        var request = URLRequest(url: baseURL.appendingPathComponent("/api/generate-image"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["prompt": prompt])
        let (data, response) = try await session.data(for: request)
        try validate(response: response, data: data)
        let result = try JSONDecoder().decode(GenerateResponse.self, from: data)
        guard let imageData = Data(base64Encoded: result.image),
              let image = UIImage(data: imageData) else {
            throw APIError.invalidImage
        }
        return image
    }

    func digitize(image: UIImage, width: Double, height: Double, colors: Int, spacing: Double, outline: Bool) async throws -> Data {
        guard let imageData = image.jpegData(compressionQuality: 0.92) else {
            throw APIError.invalidImage
        }
        let boundary = "matriz-magica-\(UUID().uuidString)"
        var body = Data()
        appendMultipartText(name: "width_cm", value: String(width), boundary: boundary, body: &body)
        appendMultipartText(name: "height_cm", value: String(height), boundary: boundary, body: &body)
        appendMultipartText(name: "colors", value: String(colors), boundary: boundary, body: &body)
        appendMultipartText(name: "row_spacing_mm", value: String(spacing), boundary: boundary, body: &body)
        appendMultipartText(name: "outline", value: outline ? "true" : "false", boundary: boundary, body: &body)
        body.append("--\(boundary)\r\n".data(using: .utf8)!)
        body.append("Content-Disposition: form-data; name=\"image\"; filename=\"imagem.jpg\"\r\n".data(using: .utf8)!)
        body.append("Content-Type: image/jpeg\r\n\r\n".data(using: .utf8)!)
        body.append(imageData)
        body.append("\r\n--\(boundary)--\r\n".data(using: .utf8)!)

        var request = URLRequest(url: baseURL.appendingPathComponent("/api/digitize"))
        request.httpMethod = "POST"
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        let (data, response) = try await session.data(for: request)
        try validate(response: response, data: data)
        let result = try JSONDecoder().decode(DigitizeResponse.self, from: data)
        guard let pesData = Data(base64Encoded: result.pes) else {
            throw APIError.invalidResponse
        }
        return pesData
    }

    private func validate(response: URLResponse, data: Data) throws {
        guard let http = response as? HTTPURLResponse else {
            throw APIError.invalidResponse
        }
        guard (200..<300).contains(http.statusCode) else {
            let message = (try? JSONDecoder().decode(ErrorResponse.self, from: data).detail) ?? "Falha no servidor."
            throw APIError.server(message)
        }
    }

    private func appendMultipartText(name: String, value: String, boundary: String, body: inout Data) {
        body.append("--\(boundary)\r\n".data(using: .utf8)!)
        body.append("Content-Disposition: form-data; name=\"\(name)\"\r\n\r\n".data(using: .utf8)!)
        body.append(value.data(using: .utf8)!)
        body.append("\r\n".data(using: .utf8)!)
    }
}

private struct GenerateResponse: Decodable {
    let image: String
}

private struct DigitizeResponse: Decodable {
    let pes: String
}

private struct ErrorResponse: Decodable {
    let detail: String
}
