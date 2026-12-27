using System.IO ;

using Newtonsoft.Json.Linq ;
using UnityEditor ;
using UnityEditor.SceneManagement ;
using UnityEngine ;
using UnityEngine.SceneManagement ;

namespace EventSceneMaster.Acceptance
{
	/// <summary>代表配布物を描画付きの Unity Play Mode に接続します。</summary>
	public static class UnityLiveAcceptanceDriver
	{
		/// <summary>検証用のシーンを生成して Play Mode を開始します。</summary>
		public static void Run()
		{
			string data = Path.Combine( Application.dataPath, "AcceptanceData", "EventScenes", "EventSceneAssets" ) ;
			var manifest = JObject.Parse( File.ReadAllText( Path.Combine( data, "EventSceneAssets.json" ) ) )[ "assets" ] ;
			var textures = manifest[ "Character" ][ "dependencies" ].Values<string>() ;
			string image = System.Linq.Enumerable.First( textures, path => path.EndsWith( "/Body.png" ) ) ;
			EditorSceneManager.NewScene( NewSceneSetup.EmptyScene, NewSceneMode.Single ) ;
			var cameraObject = new GameObject( "Game camera", typeof( Camera ), typeof( AudioListener ) ) ;
			var camera = cameraObject.GetComponent<Camera>() ;
			camera.clearFlags = CameraClearFlags.SolidColor ;
			camera.backgroundColor = new Color32( 48, 124, 188, 255 ) ;
			var probe = new GameObject( "Acceptance audio", typeof( AudioSource ) ).AddComponent<UnityLiveAcceptance>() ;
			probe.Character = AssetDatabase.LoadAssetAtPath<Texture2D>( AssetPath( data, image ) ) ;
			probe.Theme = AssetDatabase.LoadAssetAtPath<AudioClip>( AssetPath( data, ( string )manifest[ "Theme" ][ "path" ] ) ) ;
			probe.Pickup = AssetDatabase.LoadAssetAtPath<AudioClip>( AssetPath( data, ( string )manifest[ "Pickup" ][ "path" ] ) ) ;
			probe.EvidenceDirectory = Path.Combine( Directory.GetParent( Application.dataPath ).FullName, "LiveEvidence" ) ;
			EditorSceneManager.SaveScene( SceneManager.GetActiveScene(), "Assets/AcceptanceLive.unity" ) ;
			EditorWindow.GetWindow( typeof( EditorWindow ).Assembly.GetType( "UnityEditor.GameView" ) ).Focus() ;
			EditorApplication.EnterPlaymode() ;
		}

		// マニフェスト基準のパスを Unity のアセットパスへ解決します。
		private static string AssetPath( string directory, string relative )
		{
			string path = Path.GetFullPath( Path.Combine( directory, relative ) ) ;
			return "Assets/" + Path.GetRelativePath( Application.dataPath, path ).Replace( '\\', '/' ) ;
		}
	}
}
