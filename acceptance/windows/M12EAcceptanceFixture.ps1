$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

Add-Type -TypeDefinition @'
using System;
using System.Windows.Forms;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Forms.Integration;
using WpfButton = System.Windows.Controls.Button;
using WpfOrientation = System.Windows.Controls.Orientation;
namespace Jarvis.M12E.Acceptance
{
    public sealed class WinFormsAcceptanceForm : Form
    {
        private readonly TextBlock counter;
        private int invocationCount;

        public WinFormsAcceptanceForm()
        {
            Text = "Jarvis M12-E Windows Acceptance Fixture";
            Name = "JarvisM12EAcceptanceFixtureWindow";
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new System.Drawing.Size(420, 150);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = true;
            ShowInTaskbar = true;

            StackPanel panel = new StackPanel();
            panel.Margin = new System.Windows.Thickness(24);
            panel.Orientation = WpfOrientation.Vertical;
            counter = new TextBlock();
            counter.Name = "JarvisM12EInvocationCounter";
            AutomationProperties.SetAutomationId(counter, "JarvisM12EInvocationCounter");
            counter.Text = "Invocation count: 0";
            counter.Margin = new System.Windows.Thickness(0, 0, 0, 16);
            panel.Children.Add(counter);

            WpfButton button = new WpfButton();
            button.Content = "Invoke acceptance action";
            button.Width = 230;
            button.Height = 36;
            AutomationProperties.SetAutomationId(button, "JarvisM12EInvokeButton");
            button.Click += delegate
            {
                invocationCount++;
                counter.Text = "Invocation count: " + invocationCount;
            };
            panel.Children.Add(button);

            ElementHost host = new ElementHost();
            host.Dock = DockStyle.Fill;
            host.Child = panel;
            Controls.Add(host);
        }
    }
}
'@ -Language CSharp -ReferencedAssemblies @(
    "System.Windows.Forms", "System.Drawing", "WindowsFormsIntegration",
    "PresentationCore", "PresentationFramework", "WindowsBase", "System.Xaml")

[System.Windows.Forms.Application]::EnableVisualStyles()
[System.Windows.Forms.Application]::SetCompatibleTextRenderingDefault($false)
[System.Windows.Forms.Application]::Run(
    (New-Object Jarvis.M12E.Acceptance.WinFormsAcceptanceForm))
