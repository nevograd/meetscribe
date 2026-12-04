import AVFoundation
import AppKit
import MeetscribeCore
import SwiftUI

/// Данные окна «Кто это?»: неназванные спикеры встречи, фрагменты их речи, сохранение имён.
@MainActor
final class WhoModel: NSObject, ObservableObject, AVAudioPlayerDelegate {
    let session: String
    private let config: EngineConfig
    private let onChanged: () -> Void

    @Published var loading = true
    @Published var error: String?
    @Published var speakers: [WhoSpeaker] = []
    @Published var knownNames: [String] = []
    @Published var typed: [String: String] = [:]
    @Published var busy: Set<String> = []
    @Published var rowErrors: [String: String] = [:]
    @Published var notes: [String] = []
    @Published var playing: String?
    @Published var txtPath: String?
    private var player: AVAudioPlayer?

    init(config: EngineConfig, session: String, onChanged: @escaping () -> Void) {
        self.config = config
        self.session = session
        self.onChanged = onChanged
    }

    func load() {
        loading = true
        error = nil
        EngineCLI.async(config, ["who", session, "--clips", "3"]) { [weak self] out in
            guard let self else { return }
            self.loading = false
            guard let result = out.decode(WhoResult.self) else {
                self.error = out.failure
                return
            }
            self.speakers = result.speakers
            self.knownNames = result.knownNames
            self.txtPath = result.txt
        }
    }

    /// Имена из базы голосов, начинающиеся с набранного.
    func suggestions(for key: String) -> [String] {
        let text = (typed[key] ?? "").trimmingCharacters(in: .whitespaces).lowercased()
        guard !text.isEmpty else { return [] }
        return knownNames.filter { $0.lowercased().hasPrefix(text) && $0.lowercased() != text }.prefix(4).map { $0 }
    }

    func save(_ speaker: WhoSpeaker, as raw: String) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !busy.contains(speaker.key) else { return }
        // «иван» и «Иван» — один человек: берём написание из базы, иначе в ней появится двойник.
        let name = knownNames.first { $0.lowercased() == trimmed.lowercased() } ?? trimmed
        busy.insert(speaker.key)
        rowErrors[speaker.key] = nil
        EngineCLI.async(config, ["name", session, speaker.key, name]) { [weak self] out in
            guard let self else { return }
            self.busy.remove(speaker.key)
            guard let result = out.decode(NameResult.self) else {
                self.rowErrors[speaker.key] = out.failure
                return
            }
            var note = "\(speaker.label) → \(result.name): "
            note += result.samplesInDb.map { "голос записан в базу (образцов: \($0))" } ?? "имя только в стенограмме, в базу голосов не записан"
            if !result.warnings.isEmpty { note += ". " + result.warnings.joined(separator: "; ") }
            self.notes.append(note)
            self.speakers.removeAll { $0.key == speaker.key }
            if result.samplesInDb != nil, !self.knownNames.contains(result.name) {
                self.knownNames = (self.knownNames + [result.name]).sorted()
            }
            self.onChanged()
        }
    }

    func skip(_ speaker: WhoSpeaker) {
        speakers.removeAll { $0.key == speaker.key }
    }

    func toggle(_ clip: Clip) {
        if playing == clip.path {
            stopPlayback()
            return
        }
        stopPlayback()
        do {
            let p = try AVAudioPlayer(contentsOf: URL(fileURLWithPath: clip.path))
            p.delegate = self
            p.play()
            player = p
            playing = clip.path
        } catch {
            rowErrors["__player"] = "не удалось проиграть фрагмент: \(error.localizedDescription)"
        }
    }

    func stopPlayback() {
        player?.stop()
        player = nil
        playing = nil
    }

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        onMain { [weak self] in self?.playing = nil }
    }
}

struct WhoView: View {
    @ObservedObject var model: WhoModel

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if model.loading {
                ProgressView("Готовлю фрагменты речи…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let error = model.error {
                VStack(alignment: .leading, spacing: 10) {
                    Text("Не удалось получить список спикеров").font(.headline)
                    Text(error).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                    Button("Повторить") { model.load() }
                }
                .padding(20)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        ForEach(model.notes, id: \.self) { note in
                            Label(note, systemImage: "checkmark.circle").font(.callout).foregroundStyle(.secondary)
                        }
                        if let e = model.rowErrors["__player"] {
                            Text(e).font(.callout).foregroundStyle(.red)
                        }
                        if model.speakers.isEmpty {
                            Text(model.notes.isEmpty ? "На этой встрече называть некого: все спикеры опознаны."
                                                     : "Больше называть некого.")
                                .font(.headline).padding(.top, 6)
                        }
                        ForEach(model.speakers) { speaker in
                            SpeakerCard(model: model, speaker: speaker)
                        }
                    }
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                Divider()
                HStack {
                    if let txt = model.txtPath {
                        Button("Открыть стенограмму") { NSWorkspace.shared.open(URL(fileURLWithPath: txt)) }
                    }
                    Spacer()
                    Text("Имя попадёт в стенограмму этой встречи, а голос — в базу, чтобы узнавать человека дальше.")
                        .font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.trailing)
                }
                .padding(10)
            }
        }
        .frame(minWidth: 580, minHeight: 440)
        .onAppear { model.load() }
        .onDisappear { model.stopPlayback() }
    }
}

private struct SpeakerCard: View {
    @ObservedObject var model: WhoModel
    let speaker: WhoSpeaker

    private var name: Binding<String> {
        Binding(get: { model.typed[speaker.key] ?? "" }, set: { model.typed[speaker.key] = $0 })
    }

    var body: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    Text(speaker.title).font(.headline)
                    if speaker.lowSpeech {
                        Text("мало речи").font(.caption)
                            .padding(.horizontal, 7).padding(.vertical, 2)
                            .background(Capsule().fill(Color.orange.opacity(0.3)))
                    }
                    Spacer()
                }
                if speaker.lowSpeech {
                    Text("Возможно, это не отдельный человек, а обрывок чужой реплики или шум. Имя появится только в стенограмме, в базу голосов не попадёт.")
                        .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                } else if let candidate = speaker.candidateText {
                    Text(candidate).font(.callout).foregroundStyle(.secondary)
                }
                if speaker.clips.isEmpty {
                    Text("Фрагменты речи недоступны: нет ни сырых дорожек, ни mp3.").font(.caption).foregroundStyle(.secondary)
                }
                ForEach(speaker.clips) { clip in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Button {
                            model.toggle(clip)
                        } label: {
                            Image(systemName: model.playing == clip.path ? "stop.fill" : "play.fill").frame(width: 14)
                        }
                        .help("Послушать фрагмент")
                        Text("«\(clip.text)»").font(.callout).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                    }
                }
                HStack(spacing: 8) {
                    TextField(speaker.lowSpeech ? "Подписать в стенограмме" : "Имя", text: name)
                        .textFieldStyle(.roundedBorder).frame(width: 190)
                        .onSubmit { model.save(speaker, as: name.wrappedValue) }
                    if !model.knownNames.isEmpty {
                        Menu("Из базы") {
                            ForEach(model.knownNames, id: \.self) { known in
                                Button(known) { model.typed[speaker.key] = known }
                            }
                        }
                        .fixedSize()
                    }
                    Button("Сохранить") { model.save(speaker, as: name.wrappedValue) }
                        .disabled(name.wrappedValue.trimmingCharacters(in: .whitespaces).isEmpty || model.busy.contains(speaker.key))
                    if let candidate = speaker.candidate, !speaker.lowSpeech {
                        Button("Да, это \(candidate)") { model.save(speaker, as: candidate) }
                            .disabled(model.busy.contains(speaker.key))
                    }
                    Button("Пропустить") { model.skip(speaker) }
                    if model.busy.contains(speaker.key) { ProgressView().controlSize(.small) }
                }
                let hints = model.suggestions(for: speaker.key)
                if !hints.isEmpty {
                    HStack(spacing: 6) {
                        Text("В базе есть:").font(.caption).foregroundStyle(.secondary)
                        ForEach(hints, id: \.self) { hint in
                            Button(hint) { model.typed[speaker.key] = hint }.buttonStyle(.link).font(.caption)
                        }
                    }
                }
                if let e = model.rowErrors[speaker.key] {
                    Text(e).font(.caption).foregroundStyle(.red).textSelection(.enabled)
                }
            }
            .padding(6)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}
